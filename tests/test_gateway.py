"""Tests for the LMNL gateway (phase 11)."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lmnl import gateway
from lmnl.memory import Memory

TIMEOUT = 20


def build_db(tmp_path: Path) -> str:
    path = str(tmp_path / "db")
    mem = Memory(path)
    try:
        old = mem.remember(
            "the payments database is Postgres 16",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/adr-007.md", "supports": True}],
            subject="payments database",
            predicate="is",
            value="Postgres 16",
        )["memory"]
        mem.remember(
            "the payments database is MySQL 8 after the migration",
            state="established",
            evidence=[{"kind": "document", "ref": "docs/migration.md", "supports": True}],
            subject="payments database",
            predicate="is",
            value="MySQL 8",
            supersedes=old["id"],
            reason="migration completed",
        )
    finally:
        mem.close()
    return path


def completion(content=None, tool_calls=None) -> dict:
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
    }


class Upstream:
    """A fake OpenAI upstream returning canned responses in order."""

    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _reply(self, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                self._reply({"object": "list", "data": [{"id": "fake"}]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": json.loads(self.rfile.read(n)),
                    }
                )
                self._reply(outer.responses.pop(0))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Gateway:
    def __init__(self, db: str, upstream: str, shell_hint: bool = False) -> None:
        self.server = gateway.serve(db, upstream, "127.0.0.1", 0, shell_hint)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def post(self, body: dict, auth: str | None = None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(
            self.base + "/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.headers, resp.read()


def ask(text="what is the payments database?", **extra) -> dict:
    return {"model": "fake", "messages": [{"role": "user", "content": text}], **extra}


class Env:
    def __init__(self, tmp_path, responses, db=None, shell_hint=False):
        self.up = Upstream(responses)
        self.gw = Gateway(db or build_db(tmp_path), self.up.url, shell_hint)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.gw.close()
        self.up.close()


def test_injection(tmp_path):
    with Env(tmp_path, [completion("Hello.")]) as env:
        env.gw.post(ask())
        msgs = env.up.requests[0]["body"]["messages"]
        assert msgs[0]["role"] == "system"
        assert "LMNL memory index" in msgs[0]["content"]
        assert gateway.GATEWAY_RULES in msgs[0]["content"]
        assert msgs[1] == {"role": "user", "content": "what is the payments database?"}


def test_injection_appends_to_existing_system(tmp_path):
    with Env(tmp_path, [completion("Hello.")]) as env:
        body = ask()
        body["messages"].insert(0, {"role": "system", "content": "Be brief."})
        env.gw.post(body)
        first = env.up.requests[0]["body"]["messages"][0]["content"]
        assert first.startswith("Be brief.\n\n")
        assert "LMNL memory index" in first


def test_no_lmnl_tools_gets_gateway_rules(tmp_path):
    with Env(tmp_path, [completion("Hello."), completion("Hello.")]) as env:
        env.gw.post(ask())
        env.gw.post(ask(tools=[{"type": "function", "function": {"name": "web_search", "parameters": {}}}]))
        for req in env.up.requests:
            system = req["body"]["messages"][0]["content"]
            assert gateway.GATEWAY_RULES in system
            assert gateway.INSTRUCTIONS not in system
            assert "call `recall`" not in system


def test_lmnl_tools_get_instructions(tmp_path):
    tools = [{"type": "function", "function": {"name": "lmnl_recall", "parameters": {}}}]
    with Env(tmp_path, [completion("Hello.")]) as env:
        env.gw.post(ask(tools=tools))
        system = env.up.requests[0]["body"]["messages"][0]["content"]
        assert gateway.INSTRUCTIONS in system
        assert gateway.GATEWAY_RULES not in system


def test_clean_reply_passthrough(tmp_path):
    canned = completion("The payments database is MySQL 8.")
    with Env(tmp_path, [canned]) as env:
        status, headers, data = env.gw.post(ask())
        assert status == 200
        assert json.loads(data) == canned
        assert headers.get("X-LMNL-Gate") is None
        assert len(env.up.requests) == 1


def test_contradicted_reply_corrected(tmp_path):
    second = completion("Memory holds MySQL 8 (docs/migration.md).")
    with Env(tmp_path, [completion("The payments database is Postgres 16."), second]) as env:
        status, headers, data = env.gw.post(ask())
        assert headers.get("X-LMNL-Gate") == "corrected"
        assert json.loads(data) == second
        assert len(env.up.requests) == 2
        msgs = env.up.requests[1]["body"]["messages"]
        assert msgs[-2] == {
            "role": "assistant",
            "content": "The payments database is Postgres 16.",
        }
        assert msgs[-1]["role"] == "user"
        assert msgs[-1]["content"].startswith("LMNL gate: ")
        assert "cite the source" in msgs[-1]["content"]


def test_no_second_retry(tmp_path):
    bad = completion("The payments database is Postgres 16.")
    with Env(tmp_path, [bad, bad]) as env:
        status, headers, _ = env.gw.post(ask())
        assert len(env.up.requests) == 2
        assert headers.get("X-LMNL-Gate") == "corrected"


def test_tool_calls_not_gated(tmp_path):
    calls = [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]
    canned = completion("The payments database is Postgres 16.", tool_calls=calls)
    with Env(tmp_path, [canned]) as env:
        _, headers, data = env.gw.post(ask())
        assert json.loads(data) == canned
        assert headers.get("X-LMNL-Gate") is None
        assert len(env.up.requests) == 1


def parse_sse(data: bytes) -> list:
    events = [e for e in data.decode().split("\n\n") if e]
    assert all(e.startswith("data: ") for e in events)
    return [e[6:] for e in events]


def test_streaming(tmp_path):
    long_text = "The payments database is MySQL 8. " + "x" * 450
    with Env(tmp_path, [completion(long_text)]) as env:
        status, headers, data = env.gw.post(ask(stream=True))
        assert headers["Content-Type"] == "text/event-stream"
        assert env.up.requests[0]["body"]["stream"] is False
        events = parse_sse(data)
        assert events[-1] == "[DONE]"
        chunks = [json.loads(e) for e in events[:-1]]
        assert chunks[0]["choices"][0]["delta"] == {"role": "assistant"}
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        assert text == long_text
        assert sum(1 for c in chunks if "content" in c["choices"][0]["delta"]) >= 3


def test_streaming_gated_content(tmp_path):
    second = completion("Memory holds MySQL 8.")
    with Env(tmp_path, [completion("The payments database is Postgres 16."), second]) as env:
        _, headers, data = env.gw.post(ask(stream=True))
        assert headers.get("X-LMNL-Gate") == "corrected"
        chunks = [json.loads(e) for e in parse_sse(data)[:-1]]
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        assert text == "Memory holds MySQL 8."


def test_shell_hint_exact_text(tmp_path):
    db = build_db(tmp_path)
    db_path = os.path.abspath(db)
    with Env(tmp_path, [completion("Hello.")], db=db, shell_hint=True) as env:
        env.gw.post(ask())
        system = env.up.requests[0]["body"]["messages"][0]["content"]
    line = (
        f'"{sys.executable}" -m lmnl.cli --db "{db_path}" '
        'recall "{\\"query\\": \\"payments database\\"}"'
    )
    hint = (
        "If you can run shell commands, query memory with the LMNL CLI, which prints JSON:\n"
        + line
        + "\nOther commands: index, check (subject, predicate, value), explain (memory_id). "
        "Run recall or check before stating a fact."
    )
    assert f"{gateway.GATEWAY_RULES}\n\n{hint}\n\n" in system
    assert system.index(hint) < system.index("LMNL memory index")


def test_shell_hint_flag_on_and_off(tmp_path):
    db = build_db(tmp_path)
    db_path = os.path.abspath(db)
    with Env(tmp_path, [completion("Hello.")], db=db, shell_hint=True) as env:
        env.gw.post(ask())
        on = env.up.requests[0]["body"]["messages"][0]["content"]
    assert "-m lmnl.cli" in on
    assert db_path in on
    with Env(tmp_path, [completion("Hello.")], db=db) as env:
        env.gw.post(ask())
        off = env.up.requests[0]["body"]["messages"][0]["content"]
    assert "-m lmnl.cli" not in off
    assert db_path not in off


def test_shell_hint_not_added_with_lmnl_tools(tmp_path):
    tools = [{"type": "function", "function": {"name": "lmnl_recall", "parameters": {}}}]
    with Env(tmp_path, [completion("Hello.")], shell_hint=True) as env:
        env.gw.post(ask(tools=tools))
        system = env.up.requests[0]["body"]["messages"][0]["content"]
    assert "-m lmnl.cli" not in system


def test_authorization_forwarded(tmp_path):
    with Env(tmp_path, [completion("Hi.")]) as env:
        env.gw.post(ask(), auth="Bearer sk-test")
        assert env.up.requests[0]["auth"] == "Bearer sk-test"
        req = urllib.request.Request(
            env.gw.base + "/v1/models", headers={"Authorization": "Bearer sk-m"}
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            assert json.loads(resp.read())["data"][0]["id"] == "fake"
        assert env.up.requests[1]["auth"] == "Bearer sk-m"


def test_unknown_route_404(tmp_path):
    with Env(tmp_path, []) as env:
        try:
            urllib.request.urlopen(env.gw.base + "/nope", timeout=TIMEOUT)
        except urllib.error.HTTPError as err:
            assert err.code == 404
        else:
            raise AssertionError("expected 404")


def test_non_local_host_refused():
    assert gateway.main(["--db", "x", "--upstream", "http://u", "--host", "0.0.0.0"]) == 2


def test_broken_store_forwards_untouched(tmp_path):
    canned = completion("The payments database is Postgres 16.")
    with Env(tmp_path, [canned], db=str(tmp_path / "missing")) as env:
        body = ask()
        _, headers, data = env.gw.post(body)
        assert json.loads(data) == canned
        assert env.up.requests[0]["body"] == body
        assert headers.get("X-LMNL-Gate") is None
