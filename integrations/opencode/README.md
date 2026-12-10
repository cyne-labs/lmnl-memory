# LMNL for opencode (v2)

`opencode.json` at the repo root registers the LMNL MCP server (V2 shape: `mcp.servers.lmnl`, no `enabled` key).

`"codemode": false` is required. With opencode's default Code Mode, MCP tools sit behind a wrapper and the model did not find the `lmnl_*` tools in a live test.

opencode adds the server's `instructions` to the system prompt, so the LMNL rules reach the model. The model can call `index` and `verify_reply` through MCP.

No plugin is shipped. The installed opencode (2.0.32) is a binary with no V2 plugin type definitions on disk:
- the only types found (`@opencode-ai/plugin` 1.17.11 under `~/.config/opencode`) have no `session` or `event` on the plugin context;
- strings in the binary show `session.hook("context")` and a `session.idle` event with `sessionID`, but not the shape of `event.system` entries, how to read a message's text, or the `session.prompt` arguments.

So the index injection and enforced reply gate are not wired here. Reply checking is by tool only: the model is told to call `verify_reply`. If the V2 plugin types become available, a plugin can be added on top of `python -m lmnl.cli index` and `verify_reply` (exit 1 when CONTRADICTED).

Verify: run `opencode` in the repo and ask what database payments run on; the model should call `lmnl_*` tools.
