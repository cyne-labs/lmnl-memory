"""Read-only live graph viewer for an LMNL memory store.

Usage::

    python -m lmnl.viewer --db PATH [--port 8765] [--host 127.0.0.1]

The viewer serves one page and one JSON endpoint.  It never writes: every
request opens a fresh read-only :class:`lmnl.store.Store` on its own thread
and closes it again, so it can run beside the MCP server that holds the
writer lock.  Relate connections are thread-bound, which is why no
connection is shared between requests.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from . import rules
from .store import Store

_PACKAGE = __package__ or "lmnl"
_PAGE_NAME = "viewer_page.html"
_PAGE_PLACEHOLDER = "{{STORE_PATH}}"
_page_cache: bytes | None = None

# DNS-rebinding defence: the page is only ever served under these names.
_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "img-src 'self' data:"
)

_FONT_FILES = frozenset(
    {
        "public-sans-latin-400-normal.woff2",
        "public-sans-latin-500-normal.woff2",
        "spectral-latin-400-normal.woff2",
        "spectral-latin-500-normal.woff2",
        "spectral-latin-400-italic.woff2",
    }
)

_EDGE_ORDER = {
    "SUPPORTED_BY": 0,
    "REFUTED_BY": 1,
    "DERIVED_FROM": 2,
    "SUPERSEDES": 3,
    "CITES": 4,
}


def _num_id(identifier: str) -> tuple[str, int]:
    """Sort key for ids like ``m-2`` so ``m-2`` sorts before ``m-10``."""
    prefix, _, number = str(identifier).partition("-")
    try:
        return (prefix, int(number))
    except ValueError:
        return (str(identifier), 0)


def _grounded(store: Store) -> dict[str, bool]:
    """Grounding exactly as :mod:`lmnl.memory` computes it."""
    memories: dict[str, tuple[str, list[str]]] = {}
    for row in store.rows(
        "MATCH (m:Memory) OPTIONAL MATCH (m)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS id, m.state AS state, m.superseded AS superseded, "
        "collect(s.id) AS sources"
    ):
        state = "superseded" if row["superseded"] else row["state"]
        memories[row["id"]] = (
            state,
            [source for source in row["sources"] if source is not None],
        )
    return rules.grounded_map(memories)


def _edge_rows(store: Store) -> list[dict]:
    edges: list[dict] = []

    for row in store.rows(
        "MATCH (m:Memory)-[r:SUPPORTED_BY|REFUTED_BY]->(e:Evidence) "
        "RETURN type(r) AS type, m.id AS from, e.id AS to"
    ):
        edges.append({"type": row["type"], "from": row["from"], "to": row["to"]})

    for row in store.rows(
        "MATCH (m:Memory)-[:DERIVED_FROM]->(s:Memory) "
        "RETURN m.id AS from, s.id AS to"
    ):
        edges.append(
            {"type": "DERIVED_FROM", "from": row["from"], "to": row["to"]}
        )

    for row in store.rows(
        "MATCH (m:Memory)-[r:SUPERSEDES]->(o:Memory) "
        "RETURN m.id AS from, o.id AS to, r.reason AS reason"
    ):
        edge = {"type": "SUPERSEDES", "from": row["from"], "to": row["to"]}
        if row["reason"] is not None:
            edge["reason"] = row["reason"]
        edges.append(edge)

    for row in store.rows(
        "MATCH (c:Check)-[:CITES]->(m:Memory) "
        "RETURN c.id AS from, m.id AS to"
    ):
        edges.append({"type": "CITES", "from": row["from"], "to": row["to"]})

    edges.sort(
        key=lambda edge: (
            _EDGE_ORDER.get(edge["type"], 99),
            _num_id(edge["from"]),
            _num_id(edge["to"]),
        )
    )
    return edges


def build_graph(path: str) -> dict:
    """Read the whole graph from ``path`` and return the JSON body.

    Raises whatever ``relate`` raises when the store is missing or locked;
    the HTTP layer turns that into a 503.
    """
    store = Store(path, read_only=True)
    try:
        grounded = _grounded(store)

        memories = []
        for row in store.rows(
            "MATCH (m:Memory) RETURN m.id AS id, m.text AS text, "
            "m.state AS state, m.seen AS seen, m.subject AS subject, "
            "m.predicate AS predicate, m.value AS value, "
            "m.superseded AS superseded, m.created_at AS created_at, "
            "m.updated_at AS updated_at"
        ):
            memories.append(
                {
                    "id": row["id"],
                    "text": row["text"] or "",
                    "state": row["state"] or "",
                    "seen": int(row["seen"] or 0),
                    "subject": row["subject"],
                    "predicate": row["predicate"],
                    "value": row["value"],
                    "superseded": bool(row["superseded"]),
                    "grounded": bool(grounded.get(row["id"], False)),
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"] or row["created_at"],
                }
            )
        memories.sort(key=lambda memory: _num_id(memory["id"]))

        evidence = [
            {
                "id": row["id"],
                "kind": row["kind"] or "",
                "ref": row["ref"] or "",
                "excerpt": row["excerpt"] or "",
                "verified_at": row["verified_at"],
                "digest": row["digest"],
            }
            for row in store.rows(
                "MATCH (e:Evidence) RETURN e.id AS id, e.kind AS kind, "
                "e.ref AS ref, e.excerpt AS excerpt, "
                "e.verified_at AS verified_at, e.digest AS digest"
            )
        ]
        evidence.sort(key=lambda item: (item["ref"], _num_id(item["id"])))

        checks = [
            {
                "id": row["id"],
                "verdict": row["verdict"] or "",
                "subject": row["subject"],
                "predicate": row["predicate"],
                "value": row["value"],
                "at": row["at"],
            }
            for row in store.rows(
                "MATCH (c:Check) RETURN c.id AS id, c.verdict AS verdict, "
                "c.subject AS subject, c.predicate AS predicate, "
                "c.value AS value, c.at AS at"
            )
        ]
        checks.sort(key=lambda check: _num_id(check["id"]))

        transitions: dict[str, list[dict]] = {}
        for row in store.rows(
            "MATCH (t:Transition)-[:OF]->(m:Memory) "
            "RETURN m.id AS memory, t.seq AS seq, "
            "t.from_state AS from_state, t.to_state AS to_state, "
            "t.reason AS reason, t.at AS at"
        ):
            transitions.setdefault(row["memory"], []).append(
                {
                    "seq": int(row["seq"]),
                    "from_state": row["from_state"],
                    "to_state": row["to_state"],
                    "reason": row["reason"],
                    "at": row["at"],
                }
            )
        for history in transitions.values():
            history.sort(key=lambda step: step["seq"])
        transitions = dict(sorted(transitions.items(), key=lambda kv: _num_id(kv[0])))

        body = {
            "memories": memories,
            "evidence": evidence,
            "edges": _edge_rows(store),
            "checks": checks,
            "transitions": transitions,
        }
    finally:
        store.close()

    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    body["version"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return body


def _page(path: str) -> bytes:
    global _page_cache
    if _page_cache is None:
        _page_cache = (
            resources.files(_PACKAGE).joinpath(_PAGE_NAME).read_bytes()
        )
    return _page_cache.replace(
        _PAGE_PLACEHOLDER.encode("utf-8"),
        html.escape(path, quote=True).encode("utf-8"),
    )


def _handler_for(path: str):
    class ViewerHandler(BaseHTTPRequestHandler):
        server_version = "LMNLViewer/0.1"

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if not self._host_allowed():
                self._send_json(403, {"error": "forbidden host"})
                return
            route = urlsplit(self.path).path
            if route == "/":
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    _page(path),
                    extra_headers=(("Content-Security-Policy", _CSP),),
                )
            elif route == "/api/graph":
                try:
                    payload = json.dumps(build_graph(path)).encode("utf-8")
                except Exception as exc:  # noqa: BLE001 - report any store error
                    self._send_json(503, {"error": str(exc)})
                    return
                self._send(200, "application/json; charset=utf-8", payload)
            elif route.startswith("/fonts/") and route[len("/fonts/"):] in _FONT_FILES:
                name = route[len("/fonts/"):]
                font = Path(__file__).parent / "fonts" / name
                self._send(200, "font/woff2", font.read_bytes())
            else:
                self._send_json(404, {"error": "not found"})

        def do_HEAD(self) -> None:  # noqa: N802 - http.server API
            self._not_found()

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            self._not_found()

        def do_PUT(self) -> None:  # noqa: N802 - http.server API
            self._not_found()

        def do_DELETE(self) -> None:  # noqa: N802 - http.server API
            self._not_found()

        def _not_found(self) -> None:
            if not self._host_allowed():
                self._send_json(403, {"error": "forbidden host"})
                return
            self._send_json(404, {"error": "not found"})

        def _host_allowed(self) -> bool:
            """Accept only local names, optionally with this server's port."""
            raw = (self.headers.get("Host") or "").strip()
            if not raw:
                return False
            if raw.startswith("["):
                end = raw.find("]")
                if end < 0:
                    return False
                host = raw[: end + 1]
                rest = raw[end + 1 :]
                if rest and not rest.startswith(":"):
                    return False
                port = rest[1:]
            else:
                host, sep, port = raw.partition(":")
                if ":" in host or (sep and not port):
                    return False
            if host.lower() not in _ALLOWED_HOSTS:
                return False
            if not port:
                return True
            try:
                return int(port) == self.server.server_address[1]
            except (TypeError, ValueError):
                return False

        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send(
            self,
            status: int,
            content_type: str,
            payload: bytes,
            extra_headers: tuple[tuple[str, str], ...] = (),
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for name, value in extra_headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            self.wfile.write(payload)

        def _send_json(self, status: int, body: dict) -> None:
            self._send(
                status,
                "application/json; charset=utf-8",
                json.dumps(body).encode("utf-8"),
            )

    return ViewerHandler


class ViewerServer(ThreadingHTTPServer):
    """Threaded HTTP server; one short-lived read-only store per request."""

    daemon_threads = True
    allow_reuse_address = True


def create_server(
    path: str, host: str = "127.0.0.1", port: int = 8765
) -> ViewerServer:
    """Build (but do not start) a viewer server for the store at ``path``."""
    return ViewerServer((host, port), _handler_for(path))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl-viewer",
        description="Read-only live graph viewer for an LMNL memory store.",
    )
    parser.add_argument("--db", required=True, help="path to the Relate store")
    parser.add_argument(
        "--port", type=int, default=8765, help="port to listen on (default 8765)"
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind (default 127.0.0.1)",
    )
    args = parser.parse_args(argv)

    server = create_server(args.db, args.host, args.port)
    host, port = server.server_address[:2]
    print(f"LMNL viewer: http://{host}:{port}/", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
