"""LMNL gateway: an OpenAI-compatible proxy that enforces LMNL.

``python -m lmnl.gateway --db PATH --upstream URL [--port 8788]``

Request path: the memory rules and the index are added to the system
prompt. Response path: a final answer (no tool calls) goes through the
reply gate; if memory contradicts it, the model is sent back once with
the correction. Streaming requests are buffered: the upstream is called
without streaming, and the final result is replayed as SSE.

Standard library only. Binds to loopback only. The Authorization header
is forwarded to the upstream and never logged or stored. Any gateway
failure (for example a locked store) forwards the request untouched.

Phase 12: unless turned off, the gateway also serves the LMNL tools
itself. It adds ``lmnl_*`` tool definitions to the request, runs the
model's ``lmnl_*`` calls against the store, feeds the results back to the
model, and returns only the final answer (or the model's calls to the
client's own tools). The client never sees an ``lmnl_`` call.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import functools
import inspect
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .index import build_index
from .memory import Memory
from .mcp_server import INSTRUCTIONS
from . import rules, tools
from .store import Store

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
CHUNK = 200
TIMEOUT = 300


def _log(
    method: str, path: str, model: object, gate: str, tool_runs: object = 0
) -> None:
    print(
        f"lmnl.gateway {method} {path} model={model} tools={tool_runs} gate={gate}",
        file=sys.stderr,
        flush=True,
    )


GATEWAY_RULES = (
    "LMNL memory is attached to this conversation through a gateway. You cannot "
    "call memory tools here, so never write tool calls for them. The index below "
    "lists what memory holds, without values. Do not state a value for any "
    "subject in the index unless you know it from this conversation. Your final "
    "answer is checked against memory: if it contradicts a grounded fact, you "
    "will be asked to correct it."
)

MEMORY_TOOL_NAMES = frozenset(
    {"remember", "check", "recall", "fuzzy_recall", "attach_evidence", "explain",
     "index", "verify_reply"}
)


# Served tools (phase 12), in this order. attach_evidence and verify_reply
# are not served: the gateway gates the final reply itself.
SERVED_TOOLS = ("recall", "check", "explain", "index", "remember", "fuzzy_recall")
_REMEMBER_PARAMS = (
    "text", "state", "subject", "predicate", "value", "title", "evidence",
    "derived_from",
)
_LOCKED = {"error": "store is locked by another LMNL process"}
_READ_TOOLS = {
    "recall": tools.recall,
    "fuzzy_recall": tools.fuzzy_recall,
    "explain": tools.explain,
    "index": tools.index,
}


def lmnl_rules(text: str) -> str:
    """Rewrite tool names in rules text to their ``lmnl_`` names (same
    rewrite as integrations/pi/lmnl.ts)."""
    names = "|".join(sorted(MEMORY_TOOL_NAMES))
    return re.sub(f"`({names})`", r"`lmnl_\1`", text)


def _served_instructions() -> str:
    """INSTRUCTIONS with ``lmnl_`` names and without the verify_reply
    paragraph (the gateway gates the reply itself)."""
    paragraphs = [
        p for p in INSTRUCTIONS.split("\n\n") if "verify_reply" not in p
    ]
    return lmnl_rules("\n\n".join(paragraphs))


@functools.lru_cache(maxsize=1)
def _served_tool_defs() -> tuple[dict, ...]:
    """OpenAI function tools, derived from the MCP server's own tool
    definitions so descriptions and schemas have one source."""
    from .mcp_server import create_server

    listed = asyncio.run(create_server("-").list_tools())
    by_name = {t.name: t for t in listed}
    out = []
    for name in SERVED_TOOLS:
        tool = by_name[name]
        schema = copy.deepcopy(tool.input_schema)
        schema.pop("title", None)
        props = schema.get("properties", {})
        if name == "remember":
            props = {k: props[k] for k in _REMEMBER_PARAMS}
            schema["properties"] = props
            schema["required"] = [
                k for k in schema.get("required", []) if k in props
            ]
        for prop in props.values():
            prop.pop("title", None)
        out.append(
            {
                "type": "function",
                "function": {
                    "name": f"lmnl_{name}",
                    "description": inspect.cleandoc(tool.description or ""),
                    "parameters": schema,
                },
            }
        )
    return tuple(out)


def _has_lmnl_tools(body: dict) -> bool:
    """True if the request's tools include an LMNL memory tool."""
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str(fn.get("name") or "")
        if name.startswith("lmnl") or name in MEMORY_TOOL_NAMES:
            return True
    return False


def _shell_hint(db: str) -> str:
    """Paragraph telling shell-capable agents how to run the LMNL CLI."""
    py = sys.executable
    db_path = os.path.abspath(db)
    return (
        "If you can run shell commands, query memory with the LMNL CLI, which prints JSON:\n"
        f'"{py}" -m lmnl.cli --db "{db_path}" recall "{{\\"query\\": \\"payments database\\"}}"\n'
        "Other commands: index, check (subject, predicate, value), explain (memory_id). "
        "Run recall or check before stating a fact."
    )


def _inject_text(
    db: str, body: dict, shell_hint: bool = False, serve: bool = False
) -> str:
    """Index + rules text, from a fresh read-only store (thread-bound)."""
    store = Store(db, read_only=True)
    try:
        index = build_index(store)
    finally:
        store.close()
    if serve:
        return f"{index}\n\n{_served_instructions()}"
    if _has_lmnl_tools(body):
        return f"{index}\n\n{INSTRUCTIONS}"
    if shell_hint:
        return f"{GATEWAY_RULES}\n\n{_shell_hint(db)}\n\n{index}"
    return f"{GATEWAY_RULES}\n\n{index}"


def _inject(body: dict, text: str) -> dict:
    out = dict(body)
    messages = list(out.get("messages") or [])
    if messages and messages[0].get("role") == "system":
        first = dict(messages[0])
        content = first.get("content")
        if isinstance(content, list):
            first["content"] = list(content) + [
                {"type": "text", "text": text}
            ]
        else:
            first["content"] = f"{content or ''}\n\n{text}" if content else text
        messages[0] = first
    else:
        messages.insert(0, {"role": "system", "content": text})
    out["messages"] = messages
    return out


def _parse_args(raw: object) -> dict:
    if raw is None or raw == "":
        return {}
    args = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(args, dict):
        raise ValueError("arguments must be a JSON object")
    return args


def _run_tool(db: str, docs_root: str, call: dict) -> dict:
    """Run one ``lmnl_*`` call. Always returns a dict; never raises."""
    fn = call.get("function") or {}
    name = str(fn.get("name") or "")[len("lmnl_"):]
    try:
        args = _parse_args(fn.get("arguments"))
    except ValueError as err:  # includes json.JSONDecodeError
        return {"error": f"bad arguments: {err}"}
    if name not in SERVED_TOOLS:
        return {"error": f"unknown tool: lmnl_{name}"}
    try:
        if name in _READ_TOOLS:
            store = Store(db, read_only=True)
            try:
                return _READ_TOOLS[name](store, **args)
            finally:
                store.close()
        memory = Memory(db, docs_root=docs_root)
        try:
            if name == "check":
                return memory.check(**args)
            return tools.remember(memory, **args)
        finally:
            memory.close()
    except rules.RuleError as err:
        return {"error": str(err)}
    except Exception as err:  # noqa: BLE001 - the model gets the error
        if "storage locked" in str(err):
            return dict(_LOCKED)
        return {"error": f"{type(err).__name__}: {err}"}


def _is_lmnl(call: object) -> bool:
    fn = call.get("function") if isinstance(call, dict) else None
    name = fn.get("name") if isinstance(fn, dict) else None
    return isinstance(name, str) and name.startswith("lmnl_")


def _strip_lmnl(completion: dict) -> dict:
    """Copy of a completion without any ``lmnl_`` tool call."""
    out = copy.deepcopy(completion)
    for choice in out.get("choices") or []:
        message = choice.get("message") or {}
        calls = message.get("tool_calls")
        if not calls:
            continue
        kept = [c for c in calls if not _is_lmnl(c)]
        if kept:
            message["tool_calls"] = kept
        else:
            message.pop("tool_calls", None)
            if message.get("content") is None:
                message["content"] = ""
            if choice.get("finish_reason") == "tool_calls":
                choice["finish_reason"] = "stop"
    return out


def _verify(db: str, text: str) -> dict:
    from .tools import verify_reply

    store = Store(db, read_only=True)
    try:
        return verify_reply(store, text)
    finally:
        store.close()


class _Upstream:
    """Result of an upstream call: status, headers, raw body."""

    def __init__(self, status: int, content_type: str, data: bytes) -> None:
        self.status = status
        self.content_type = content_type
        self.data = data


def _call(url: str, method: str, data: bytes | None, auth: str | None) -> _Upstream:
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return _Upstream(
                resp.status,
                resp.headers.get("Content-Type", "application/json"),
                resp.read(),
            )
    except urllib.error.HTTPError as err:
        return _Upstream(
            err.code,
            err.headers.get("Content-Type", "application/json"),
            err.read(),
        )
    except (urllib.error.URLError, OSError) as err:
        msg = json.dumps({"error": {"message": f"upstream unreachable: {err}"}})
        return _Upstream(502, "application/json", msg.encode())


def _sse(completion: dict) -> bytes:
    """Replay a completion as chat.completion.chunk SSE events."""
    choice = (completion.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    base = {
        "id": completion.get("id", "chatcmpl-lmnl"),
        "object": "chat.completion.chunk",
        "created": completion.get("created", int(time.time())),
        "model": completion.get("model", ""),
    }

    def event(delta: dict, finish: object = None) -> bytes:
        chunk = dict(base)
        chunk["choices"] = [
            {"index": 0, "delta": delta, "finish_reason": finish}
        ]
        return b"data: " + json.dumps(chunk).encode() + b"\n\n"

    out = [event({"role": "assistant"})]
    content = message.get("content")
    if isinstance(content, str):
        for i in range(0, len(content), CHUNK):
            out.append(event({"content": content[i : i + CHUNK]}))
    calls = message.get("tool_calls")
    if calls:
        out.append(
            event(
                {
                    "tool_calls": [
                        dict(call, index=i) for i, call in enumerate(calls)
                    ]
                }
            )
        )
    out.append(event({}, choice.get("finish_reason") or "stop"))
    out.append(b"data: [DONE]\n\n")
    return b"".join(out)


def make_handler(
    db: str,
    upstream: str,
    shell_hint: bool = False,
    serve_tools: bool = True,
    max_tool_rounds: int = 6,
    docs_root: str | None = None,
):
    docs = docs_root if docs_root is not None else os.getcwd()
    if serve_tools:
        _served_tool_defs()  # derive once, before serving
    root = upstream.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # silence default logging
            pass

        def _send(self, status: int, ctype: str, data: bytes, extra=None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _relay(self, res: _Upstream, extra=None) -> None:
            self._send(res.status, res.content_type, res.data, extra)

        def do_GET(self) -> None:
            if self.path.split("?")[0] != "/v1/models":
                self._send(404, "application/json", b'{"error":"not found"}')
                return
            res = _call(
                root + self.path, "GET", None, self.headers.get("Authorization")
            )
            _log("GET", self.path, "-", "skipped")
            self._relay(res)

        def do_POST(self) -> None:
            if self.path.split("?")[0] != "/v1/chat/completions":
                self._send(404, "application/json", b'{"error":"not found"}')
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            auth = self.headers.get("Authorization")
            url = root + self.path
            model: object = "-"
            serve = False
            try:
                body = json.loads(raw)
                model = body.get("model", "-")
                serve = (
                    serve_tools
                    and not _has_lmnl_tools(body)
                    and body.get("tool_choice") != "none"
                )
                injected = _inject(body, _inject_text(db, body, shell_hint, serve))
                if serve:
                    injected["tools"] = list(injected.get("tools") or []) + [
                        copy.deepcopy(t) for t in _served_tool_defs()
                    ]
            except Exception as err:
                print(
                    f"lmnl.gateway failure ({type(err).__name__}); forwarding untouched",
                    file=sys.stderr,
                    flush=True,
                )
                _log("POST", self.path, model, "skipped")
                self._relay(_call(url, "POST", raw, auth))
                return

            want_stream = bool(body.get("stream"))
            req = dict(injected, stream=False)
            req.pop("stream_options", None)
            res = _call(url, "POST", json.dumps(req).encode(), auth)
            gate = "skipped"
            extra: dict = {}
            completion = None
            runs = 0
            limit = False
            if res.status == 200:
                try:
                    completion = json.loads(res.data)
                    if serve:
                        runs, limit, req, completion, res = self._tool_loop(
                            req, completion, res, url, auth
                        )
                    if res.status != 200:
                        completion = None
                    elif limit:
                        gate = "skipped"
                    else:
                        gate, completion = self._gate(req, completion, url, auth)
                except Exception as err:
                    print(
                        f"lmnl.gateway gate failure ({type(err).__name__})",
                        file=sys.stderr,
                        flush=True,
                    )
                    gate = "skipped"
                    completion = None
                    if serve:
                        # Last upstream response, minus any lmnl_ call.
                        try:
                            parsed = json.loads(res.data)
                            if res.status == 200 and isinstance(parsed, dict):
                                completion = _strip_lmnl(parsed)
                        except Exception:  # noqa: BLE001
                            completion = None
            _log("POST", self.path, model, gate, "limit" if limit else runs)
            if limit:
                extra["X-LMNL-Tools"] = "limit"
            elif runs:
                extra["X-LMNL-Tools"] = str(runs)
            if gate == "corrected":
                extra["X-LMNL-Gate"] = "corrected"
            if completion is None:
                self._relay(res, extra)
            elif want_stream:
                self._send(200, "text/event-stream", _sse(completion), extra)
            else:
                self._send(
                    200, "application/json", json.dumps(completion).encode(), extra
                )

        def _tool_loop(self, req: dict, completion: dict, res: _Upstream, url, auth):
            """Run the model's lmnl_ calls until it answers or calls only
            client tools. Returns (runs, limit, req, completion, res)."""
            runs = 0
            rounds = 0
            while True:
                choice = (completion.get("choices") or [{}])[0]
                message = choice.get("message") or {}
                calls = message.get("tool_calls") or []
                mine = [c for c in calls if _is_lmnl(c)]
                if not mine:
                    return runs, False, req, completion, res
                if rounds >= max_tool_rounds:
                    return runs, True, req, _strip_lmnl(completion), res
                rounds += 1
                kept = dict(message)
                kept["tool_calls"] = mine
                messages = list(req["messages"]) + [kept]
                for call in mine:
                    result = _run_tool(db, docs, call)
                    runs += 1
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id", ""),
                            "content": json.dumps(result),
                        }
                    )
                req = dict(req, messages=messages)
                res = _call(url, "POST", json.dumps(req).encode(), auth)
                if res.status != 200:
                    return runs, False, req, completion, res
                completion = json.loads(res.data)

        def _gate(self, req: dict, completion: dict, url: str, auth):
            """Return (gate, completion). Retries upstream at most once."""
            choice = (completion.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content")
            if message.get("tool_calls") or not isinstance(content, str) or not content.strip():
                return "ok", completion
            verdict = _verify(db, content)
            if verdict["ok"]:
                return "ok", completion
            notes = "; ".join(
                f["message"]
                for f in verdict["findings"]
                if f["verdict"] == "CONTRADICTED"
            )
            retry = copy.deepcopy(req)
            retry["messages"] = list(req["messages"]) + [
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": f"LMNL gate: {notes}. Correct your reply: "
                    "state what memory holds and cite the source.",
                },
            ]
            second = _call(url, "POST", json.dumps(retry).encode(), auth)
            if second.status != 200:
                # Keep the first answer rather than break the session.
                return "skipped", completion
            return "corrected", json.loads(second.data)

    return Handler


def serve(
    db: str,
    upstream: str,
    host: str,
    port: int,
    shell_hint: bool = False,
    serve_tools: bool = True,
    max_tool_rounds: int = 6,
    docs_root: str | None = None,
) -> ThreadingHTTPServer:
    class Server(ThreadingHTTPServer):
        daemon_threads = True

    return Server(
        (host, port),
        make_handler(
            db, upstream, shell_hint, serve_tools, max_tool_rounds, docs_root
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lmnl.gateway", description="OpenAI-compatible LMNL proxy."
    )
    parser.add_argument("--db", required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--shell-hint",
        action="store_true",
        help="tell shell-capable agents how to query memory with the LMNL CLI",
    )
    parser.add_argument(
        "--no-serve-tools",
        action="store_true",
        help="do not serve the lmnl_* memory tools to the model",
    )
    parser.add_argument(
        "--max-tool-rounds",
        type=int,
        default=6,
        help="most rounds of lmnl_* tool calls per request (default 6)",
    )
    parser.add_argument(
        "--docs-root",
        default=None,
        help="directory to verify document evidence against "
        "(default: the current directory)",
    )
    args = parser.parse_args(argv)
    if args.host not in LOCAL_HOSTS:
        print(
            f"lmnl.gateway: refusing non-local host {args.host!r}",
            file=sys.stderr,
        )
        return 2
    server = serve(
        args.db,
        args.upstream,
        args.host,
        args.port,
        shell_hint=args.shell_hint,
        serve_tools=not args.no_serve_tools,
        max_tool_rounds=args.max_tool_rounds,
        docs_root=args.docs_root,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
