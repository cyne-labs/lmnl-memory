"""Tests for the read-only live graph viewer."""

import http.client
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from lmnl.memory import Memory
from lmnl.viewer import create_server


def doc(ref, excerpt=""):
    return {"kind": "document", "ref": ref, "supports": True, "excerpt": excerpt}


def gen(ref):
    return {"kind": "generated", "ref": ref, "supports": True}


def seed_store(path):
    """Build the store the viewer tests read."""
    memory = Memory(str(path))
    try:
        fact = memory.remember(
            "The payments database is Postgres 16",
            state="established",
            evidence=[doc("docs/adr-007.md", "Use PostgreSQL 16")],
            subject="payments database",
            predicate="is",
            value="Postgres 16",
        )["memory"]
        assumption = memory.remember(
            "The payments team deploys on Fridays",
            evidence=[gen("chat:turn-1")],
        )["memory"]
        for turn in (2, 3):
            memory.remember(
                "The payments team deploys on Fridays",
                evidence=[gen(f"chat:turn-{turn}")],
            )
        derived = memory.remember(
            "Backups run nightly with pg_dump",
            state="derived",
            derived_from=[fact["id"]],
        )["memory"]
        replacement = memory.remember(
            "The payments database is Postgres 17",
            state="established",
            evidence=[doc("docs/adr-009.md", "Use PostgreSQL 17")],
            subject="payments database",
            predicate="is",
            value="Postgres 17",
            supersedes=fact["id"],
            reason="upgraded to Postgres 17",
        )["memory"]
        check = memory.check("payments database", "is", "Postgres 16")
    finally:
        memory.close()
    return {
        "fact": fact["id"],
        "assumption": assumption["id"],
        "derived": derived["id"],
        "replacement": replacement["id"],
        "check": check["check_id"],
    }


def start_server(path):
    server = create_server(str(path), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, thread, f"http://{host}:{port}"


def stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


def get_json(base, path="/api/graph"):
    with urllib.request.urlopen(base + path, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def get_status(base, path):
    try:
        with urllib.request.urlopen(base + path, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def raw_request(base, method, path, headers=None):
    """Send one request, returning status, headers and body as sent."""
    parts = urllib.parse.urlsplit(base)
    connection = http.client.HTTPConnection(
        parts.hostname, parts.port, timeout=30
    )
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return (
            response.status,
            {name.lower(): value for name, value in response.getheaders()},
            response.read(),
        )
    finally:
        connection.close()


@pytest.fixture
def viewer(tmp_path):
    db = tmp_path / "viewer-db"
    seeded = seed_store(db)
    server, thread, base = start_server(db)
    try:
        yield base, db, seeded
    finally:
        stop_server(server, thread)


def test_graph_returns_every_memory_with_grounding(viewer):
    base, _, seeded = viewer
    data = get_json(base)

    memories = {memory["id"]: memory for memory in data["memories"]}
    assert set(memories) == {
        seeded["fact"],
        seeded["assumption"],
        seeded["derived"],
        seeded["replacement"],
    }
    assert memories[seeded["assumption"]]["seen"] == 3
    assert memories[seeded["fact"]]["superseded"] is True
    assert memories[seeded["fact"]]["grounded"] is False
    assert memories[seeded["derived"]]["grounded"] is False
    assert memories[seeded["assumption"]]["grounded"] is False
    assert memories[seeded["replacement"]]["grounded"] is True

    expected = {
        "id",
        "text",
        "state",
        "seen",
        "subject",
        "predicate",
        "value",
        "superseded",
        "grounded",
        "created_at",
        "updated_at",
    }
    for memory in data["memories"]:
        assert set(memory) == expected


def test_graph_edges(viewer):
    base, _, seeded = viewer
    data = get_json(base)
    edges = data["edges"]

    assert any(
        edge["type"] == "SUPERSEDES"
        and edge["from"] == seeded["replacement"]
        and edge["to"] == seeded["fact"]
        and edge["reason"] == "upgraded to Postgres 17"
        for edge in edges
    )
    assert any(
        edge["type"] == "DERIVED_FROM"
        and edge["from"] == seeded["derived"]
        and edge["to"] == seeded["fact"]
        for edge in edges
    )
    for fact_id in (seeded["fact"], seeded["replacement"]):
        assert any(
            edge["type"] == "SUPPORTED_BY" and edge["from"] == fact_id
            for edge in edges
        )
    assert any(
        edge["type"] == "CITES"
        and edge["from"] == seeded["check"]
        and edge["to"] == seeded["replacement"]
        for edge in edges
    )


def test_graph_transitions_are_sequential(viewer):
    base, _, seeded = viewer
    data = get_json(base)

    history = data["transitions"][seeded["fact"]]
    seqs = [step["seq"] for step in history]
    assert seqs == sorted(seqs)
    assert history[0]["from_state"] == "none"
    assert history[-1]["reason"].startswith(
        f'superseded by {seeded["replacement"]}'
    )


def test_version_is_stable_then_changes(viewer):
    base, db, _ = viewer
    first = get_json(base)
    second = get_json(base)
    assert first["version"] == second["version"]

    writer = Memory(str(db))
    try:
        writer.remember("A note added later", state="assumption")
    finally:
        writer.close()

    third = get_json(base)
    assert third["version"] != first["version"]


def test_reads_beside_an_open_writer(viewer):
    base, db, seeded = viewer
    writer = Memory(str(db))
    try:
        data = get_json(base)
        ids = {memory["id"] for memory in data["memories"]}
        assert seeded["fact"] in ids
    finally:
        writer.close()


def test_missing_store_returns_503(tmp_path):
    server, thread, base = start_server(tmp_path / "missing-db")
    try:
        status, body = get_status(base, "/api/graph")
        assert status == 503
        payload = json.loads(body)
        assert payload["error"]
    finally:
        stop_server(server, thread)


def test_page_and_unknown_route(viewer):
    base, _, _ = viewer
    status, body = get_status(base, "/")
    assert status == 200
    assert b"LMNL memory" in body

    status, _ = get_status(base, "/nope")
    assert status == 404


def test_foreign_host_header_is_forbidden(viewer):
    base, _, _ = viewer
    port = urllib.parse.urlsplit(base).port

    status, headers, body = raw_request(
        base, "GET", "/", {"Host": "evil.example"}
    )
    assert status == 403
    assert b"error" in body
    assert headers["x-content-type-options"] == "nosniff"

    # Local names stay allowed, with or without the server's port.
    for host in ("localhost", f"localhost:{port}", f"127.0.0.1:{port}", "[::1]"):
        status, _, body = raw_request(base, "GET", "/", {"Host": host})
        assert status == 200, host
        assert b"LMNL memory" in body

    # A foreign name with our port is still refused.
    status, _, _ = raw_request(
        base, "GET", "/", {"Host": f"evil.example:{port}"}
    )
    assert status == 403


def test_responses_carry_security_headers(viewer):
    base, _, _ = viewer

    status, headers, _ = raw_request(base, "GET", "/")
    assert status == 200
    assert headers["x-content-type-options"] == "nosniff"
    policy = headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "script-src 'self' 'unsafe-inline'" in policy
    assert "font-src 'self'" in policy
    assert "googleapis" not in policy
    assert "gstatic" not in policy
    assert "connect-src 'self'" in policy
    assert "img-src 'self' data:" in policy

    status, headers, _ = raw_request(base, "GET", "/api/graph")
    assert status == 200
    assert headers["x-content-type-options"] == "nosniff"


def test_non_get_methods_are_not_found(viewer):
    base, _, _ = viewer

    status, _, body = raw_request(base, "POST", "/api/graph")
    assert status == 404
    assert json.loads(body)["error"] == "not found"

    for method, path in (
        ("HEAD", "/"),
        ("HEAD", "/api/graph"),
        ("PUT", "/api/graph"),
        ("DELETE", "/api/graph"),
    ):
        status, _, _ = raw_request(base, method, path)
        assert status == 404, method


def test_bundled_font_is_served(viewer):
    base, _, _ = viewer

    status, headers, body = raw_request(
        base, "GET", "/fonts/spectral-latin-400-normal.woff2"
    )
    assert status == 200
    assert headers["content-type"] == "font/woff2"
    assert body.startswith(b"wOF2")


@pytest.mark.parametrize("path", ["/fonts/../viewer.py", "/fonts/nope.woff2"])
def test_other_font_paths_are_not_found(viewer, path):
    base, _, _ = viewer

    status, _, _ = raw_request(base, "GET", path)
    assert status == 404


def test_page_loads_no_external_fonts(viewer):
    base, _, _ = viewer

    status, headers, body = raw_request(base, "GET", "/")
    assert status == 200
    page = body.decode("utf-8")
    assert "googleapis" not in page
    assert "gstatic" not in page
    assert "font-src 'self'" in headers["content-security-policy"]
    assert "googleapis" not in headers["content-security-policy"]
