# LMNL gateway

An OpenAI-compatible proxy for harnesses with no hooks but a settable base URL
(aider, mini-SWE-agent, Continue, litellm, the OpenAI SDK).

- Request: injects the LMNL rules and the memory index into the system prompt,
  and adds the LMNL tools (`lmnl_recall`, `lmnl_check`, `lmnl_explain`,
  `lmnl_index`, `lmnl_remember`) to the request's `tools`.
- Tool calls: when the model calls an `lmnl_` tool, the gateway runs it, feeds
  the result back to the model and calls the upstream again, all inside the
  gateway. The harness never sees these calls; it gets the final answer, or
  the model's calls to its own tools.
- Response: a final answer (no tool calls) goes through the reply gate. If
  memory contradicts it, the model is sent back once with the correction, and
  the harness only sees the corrected answer (header `X-LMNL-Gate: corrected`).

## Run

    python -m lmnl.gateway --db PATH --upstream http://localhost:11434/v1 [--port 8788] [--shell-hint]
        [--no-serve-tools] [--max-tool-rounds 6] [--docs-root DIR]

- `--no-serve-tools`: do not serve the tools. Tools are also not served when
  the request's `tool_choice` is `"none"` or when the request already includes
  LMNL tools (the client runs those itself).
- `--max-tool-rounds N` (default 6): most rounds of `lmnl_` calls per request.
  At the limit the last response is returned with `X-LMNL-Tools: limit`, minus
  its `lmnl_` calls.
- `--docs-root DIR` (default: current directory): where `lmnl_remember` verifies
  document evidence.
- `X-LMNL-Tools: <n>` on a response is the number of LMNL calls the gateway ran.
- If the model mixes `lmnl_` calls with the harness's own tool calls, the
  gateway runs only the `lmnl_` ones and asks the model again; the model
  re-issues the harness calls if it still needs them.
- If the store is locked by another LMNL process, `lmnl_check` and
  `lmnl_remember` return an error result to the model; the request still
  completes.

`--shell-hint` (off by default) also tells shell-only agents such as mini-SWE-agent how to query memory with the LMNL CLI. For agents that parse actions from plain text (mini-SWE-agent), use `--no-serve-tools --shell-hint`: in a live test with a local 27B model, served tool definitions made the model mix tool-call markup into its text actions. With `--no-serve-tools --shell-hint` it ran `lmnl.cli recall`, found the grounded fact, and submitted the right answer.

Then point the harness at it:

    export OPENAI_BASE_URL=http://127.0.0.1:8788/v1   # OpenAI SDK, aider, litellm
    export OPENAI_API_BASE=http://127.0.0.1:8788/v1   # older aider/litellm

Works with llama.cpp server and Ollama (use their `/v1` endpoint as upstream).
The Authorization header is forwarded as is, never logged or stored.

## Notes

- The model must support tool calling. Most current models do. For llama.cpp,
  start the server with `--jinja`.
- Hidden history: the harness never sees the `lmnl_` calls, so on its next
  request the model has no record of earlier lookups and may look them up
  again.

- Buffering: the gateway calls the upstream without streaming so it can gate
  the whole reply, then replays it as SSE. Streaming clients get no
  incremental output.
- Binds to loopback only; any other `--host` is refused (exit 2).
- API-key and local-model setups only. Never proxy subscription traffic.
- A gateway failure (for example a missing store) forwards the request untouched.
