# LMNL gateway

An OpenAI-compatible proxy for harnesses with no hooks but a settable base URL
(aider, mini-SWE-agent, Continue, litellm, the OpenAI SDK).

- Request: injects the LMNL rules and the memory index into the system prompt.
- Response: a final answer (no tool calls) goes through the reply gate. If
  memory contradicts it, the model is sent back once with the correction, and
  the harness only sees the corrected answer (header `X-LMNL-Gate: corrected`).

## Run

    python -m lmnl.gateway --db PATH --upstream http://localhost:11434/v1 [--port 8788] [--shell-hint]

`--shell-hint` (off by default) also tells shell-only agents such as mini-SWE-agent how to query memory with the LMNL CLI.

Then point the harness at it:

    export OPENAI_BASE_URL=http://127.0.0.1:8788/v1   # OpenAI SDK, aider, litellm
    export OPENAI_API_BASE=http://127.0.0.1:8788/v1   # older aider/litellm

Works with llama.cpp server and Ollama (use their `/v1` endpoint as upstream).
The Authorization header is forwarded as is, never logged or stored.

## Notes

- Buffering: the gateway calls the upstream without streaming so it can gate
  the whole reply, then replays it as SSE. Streaming clients get no
  incremental output.
- Binds to loopback only; any other `--host` is refused (exit 2).
- API-key and local-model setups only. Never proxy subscription traffic.
- A gateway failure (for example a missing store) forwards the request untouched.
