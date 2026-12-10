# Phase 11 spec: LMNL gateway (an OpenAI-compatible proxy)

## Why

Some harnesses have no hooks, but many let you set the model's base URL. Examples: aider, mini-SWE-agent, Continue, and anything built on litellm or the OpenAI SDK. For those, a local proxy between the harness and an OpenAI-compatible model enforces LMNL with no harness code:
- **Request:** inject the memory rules and the index into the system prompt.
- **Response:** when the model's turn is a final answer (no tool calls), run the reply gate. If memory contradicts the answer, send the model back once with the correction. The harness only sees the corrected answer.

This applies only to API-key and local-model setups. Never proxy subscription traffic; the README must say so.

## `lmnl/gateway.py`

`python -m lmnl.gateway --db PATH --upstream URL [--port 8788] [--host 127.0.0.1]`

- Standard library only: `http.server` with `ThreadingHTTPServer`, and `urllib.request` for upstream calls. No new dependencies.
- Bind to `127.0.0.1` only. Refuse any `--host` other than `127.0.0.1`, `localhost` or `::1`.
- **Routes:**
  - `POST /v1/chat/completions`: the main path.
  - `GET /v1/models`: pass-through.
  - Everything else: 404.
- **Auth:** forward the request's `Authorization` header to the upstream unchanged. Never log it or store it.
- **Request path:**
  1. Parse the JSON body.
  2. Build `index` + rules text: the index from `lmnl.index.build_index` on a fresh read-only Store, the rules from `INSTRUCTIONS` in `lmnl/mcp_server.py`.
  3. Prepend it as a system message, or append it to an existing first system message, separated by a blank line.
  4. Do not mutate other messages.
- **Response path (non-streaming):** call the upstream with `stream: false`.
  - If the choice has `tool_calls`, or no text content, return it unchanged.
  - Otherwise run the shared `verify_reply` function on the content.
  - If it is ok, return the response unchanged.
  - If it is not ok:
    1. Append the assistant message, plus a user message `LMNL gate: <messages>. Correct your reply: state what memory holds and cite the source.`
    2. Call the upstream once more, and return that second response.
    3. Add the header `X-LMNL-Gate: corrected` to it.
    4. Never retry more than once.
- **Streaming (`stream: true`):** call the upstream with `stream: false`, apply the same logic, then emit the final result to the client as a valid SSE stream:
  1. one `chat.completion.chunk` with the role;
  2. the content, in chunks of about 200 characters;
  3. tool calls, if any, in one chunk;
  4. a finish chunk;
  5. `data: [DONE]`.

  Document that the gateway buffers output.
- **Errors:** an upstream error status or body is passed through as is. A gateway failure, such as a locked store, makes it skip injection and the gate, and forward the request untouched. It logs one stderr line. Never break the user's session.
- **Logging:** one stderr line per request: method, path, model, `gate=ok|corrected|skipped`. No message content.

## Tests: `tests/test_gateway.py`

Use a fake upstream: a `ThreadingHTTPServer` on an ephemeral port in a thread, returning canned responses and recording the requests it receives. Run the gateway in a thread on another ephemeral port, against a tmp store seeded with the payments story: Postgres 16 superseded by MySQL 8, with document evidence, via `Memory` with no docs_root.

- **Injection:** the upstream receives a system message containing "LMNL memory index" and the rules.
- **Clean reply:** passed through unchanged, and the upstream was called once.
- **Contradicted reply:** "The payments database is Postgres 16." The second call includes the gate message, the client gets the second response, and the header is `corrected`.
- **Tool calls:** a response with `tool_calls` is never gated.
- **Streaming:** the client gets valid SSE ending in `[DONE]`, and the reassembled content equals the gated content.
- **Authorization:** forwarded to the upstream.
- **Binding:** a non-local `--host` is refused, with exit code 2.
- **Broken store:** a missing store forwards untouched.

Every test uses timeouts. Shut down the servers in a `finally` block.

## Docs

Write `integrations/gateway/README.md`, at most 30 lines:
- how to run it;
- example env settings: `OPENAI_BASE_URL=http://127.0.0.1:8788/v1` for the OpenAI SDK, aider and litellm;
- that it works with llama.cpp and Ollama;
- the buffering note;
- the subscription note.

Do not edit the root README; the lead will.

## STRICT RULES

- Edit only:
  - `lmnl/gateway.py`
  - `tests/test_gateway.py`
  - `integrations/gateway/README.md`
- Another agent is editing other files in this repo right now. Do not touch, stage or revert anything else.
- Prefix shell commands with `timeout 300`. Never write scripts that spawn `lmnl.mcp_server` and read its stdio.
- Run `timeout 300 .venv/Scripts/python -m pytest -q tests/test_gateway.py`, then the full suite.
- Commit only your three files, with a plain message and no Co-Authored-By trailer. Do not push.
