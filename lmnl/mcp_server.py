"""LMNL's MCP server: eight tools over stdio, and the only writer to memory.

The server exposes ``remember``, ``check``, ``recall``, ``fuzzy_recall``, ``attach_evidence``,
``explain``, ``index`` and ``verify_reply``. There is deliberately no raw
Cypher tool: every write goes through :class:`lmnl.memory.Memory`, so the
verification rules apply.

A ``Memory`` (and the Relate connection inside it) belongs to the thread that
created it, while the MCP runtime invokes tools from the event loop.  All
memory work therefore runs on one dedicated worker thread and async handlers
await the result with ``asyncio.wrap_future``.

Run it with ``python -m lmnl.mcp_server --db PATH`` (or the ``lmnl-mcp``
console script).  Only MCP protocol messages reach stdout; logs go to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import Field

from . import rules, tools
from .memory import Memory

INSTRUCTIONS = (
    "LMNL is your memory, with a burden of proof.\n\n"
    "At the start of a task, read the memory index (given at session start, "
    "or call `index`). Before answering anything about the user's world, "
    "call `recall` for the relevant subject. Skip that only if the same "
    "information is already fresh in this session: you read it from its "
    "source this session, or an earlier `recall` or `check` this session "
    "returned it.\n\n"
    "Before stating a fact as true, call `check` with its subject, predicate "
    "and value. If the verdict is CONTRADICTED, do not state it; say what "
    "memory holds and cite the source. If it is UNGROUNDED or UNKNOWN, "
    "present it as unverified.\n\n"
    "Only `recall` results with `fact: true` are facts. If `recall` finds "
    "nothing, try `fuzzy_recall` before concluding that memory has nothing.\n\n"
    "Before sending a final answer that states facts about the user's world, "
    "call `verify_reply` with your draft. If it is not ok, correct the "
    "draft first.\n\n"
    "Save anything worth remembering with `remember`, with a short `title` "
    "saying what it is about. A memory only counts as established when a "
    "real source supports it: a document you quote exactly, or your own "
    "observation. Never your own generated text. Repeating a claim does not "
    "make it established.\n\n"
    "Use `explain` to show why a memory is in its state."
)

_STATE_HELP = (
    "Requested state: one of established, assumption, verifiable, created or "
    "derived. Evidence decides the stored state; repetition never promotes a "
    "memory."
)

_EVIDENCE_HELP = (
    'A list of evidence items, each {"kind": "document"|"observation"|'
    '"generated", "ref": "...", "supports": true|false, "excerpt": "..."} '
    "('excerpt' is optional). For document evidence, ref must be a file path "
    "relative to the project and excerpt must quote an exact passage from "
    "that file; the server checks the quote before anything is stored. "
    "Generated evidence (anything the model wrote) never establishes a "
    "memory; only document or observation evidence does."
)


# --------------------------------------------------------------- worker


class _MemoryWorker:
    """Owns the one ``Memory`` and the one thread allowed to touch it."""

    def __init__(self, db_path: str, docs_root: str | None = None) -> None:
        self._db_path = db_path
        self._docs_root = docs_root
        self._executor: ThreadPoolExecutor | None = None
        self._memory: Memory | None = None

    def _executor_for_call(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="lmnl-memory"
            )
        return self._executor

    def _memory_on_worker(self) -> Memory:
        # Only ever called on the executor's single worker thread.
        if self._memory is None:
            self._memory = Memory(self._db_path, docs_root=self._docs_root)
        return self._memory

    def _call(self, method: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        memory = self._memory_on_worker()
        return getattr(memory, method)(*args, **kwargs)

    async def call(self, method: str, /, *args: Any, **kwargs: Any) -> Any:
        """Run one ``Memory`` method on the worker thread and await it."""
        future = self._executor_for_call().submit(self._call, method, args, kwargs)
        return await asyncio.wrap_future(future)

    def _call_tool(self, tool: str, kwargs: dict[str, Any]) -> Any:
        """Run one :mod:`lmnl.tools` function on the worker thread."""
        memory = self._memory_on_worker()
        fn = getattr(tools, tool)
        target = memory if tool in ("remember", "attach_evidence") else memory._store
        return fn(target, **kwargs)

    async def call_tool(self, tool: str, /, **kwargs: Any) -> Any:
        """Run one :mod:`lmnl.tools` function on the worker thread and await it."""
        future = self._executor_for_call().submit(self._call_tool, tool, kwargs)
        return await asyncio.wrap_future(future)

    def _close_memory(self) -> None:
        # Runs on the worker thread: the Memory must be closed where it lives.
        if self._memory is not None:
            self._memory.close()
            self._memory = None

    async def close(self) -> None:
        executor = self._executor
        self._executor = None
        if executor is None:
            return
        try:
            await asyncio.wrap_future(executor.submit(self._close_memory))
        finally:
            executor.shutdown(wait=True)


# ------------------------------------------------------------- summaries


def _tag(memory: dict) -> str:
    fact = bool(memory["grounded"]) and not memory["superseded"]
    return f'{memory["state"]}, fact' if fact else memory["state"]


def _remember_summary(result: dict) -> str:
    memory = result["memory"]
    memory_id = memory["id"]
    state = memory["state"]
    if not result["created"]:
        return f'{memory_id} seen {memory["seen"]} times; still {state}'

    note = result["note"]
    # Memory's note may open with "stored as <state>: "; drop that lead-in
    # so the summary does not repeat itself.
    for lead in (
        f"stored as {state}: ",
        f"stored as an {state}: ",
        f"stored as a {state}: ",
        f"stored as {state} ",
        f"stored as an {state} ",
        f"stored as a {state} ",
    ):
        if note.startswith(lead):
            note = note[len(lead) :]
            break
    note = note.removeprefix("with ")

    if "; supersedes " in note:
        supersede_note = note.split("; supersedes ", 1)[1]
        return f"stored {memory_id} as {state}; supersedes {supersede_note}"
    return f"stored {memory_id} as {state}: {note}"


def _check_summary(result: dict) -> str:
    citations: list[str] = []
    for entry in result["cited"]:
        citations.append(entry["id"])
        for item in entry.get("evidence", []):
            citations.append(f'source {item["ref"]}')
    detail = f' ({", ".join(citations)})' if citations else ""
    return f'{result["verdict"]}: {result["reason"]}{detail}'


def _recall_summary(results: list[dict]) -> str:
    if not results:
        return "no memories matched"
    return "\n".join(
        f'{entry["id"]} [{_tag(entry)}] {entry["text"]}' for entry in results
    )


def _attach_summary(result: dict) -> str:
    memory = result["memory"]
    old_state = result["old_state"]
    new_state = memory["state"]
    if old_state == new_state:
        return f'{memory["id"]} unchanged ({new_state})'
    return f'{memory["id"]}: {old_state} -> {new_state} ({result["note"]})'


def _explain_summary(result: dict) -> str:
    memory = result["memory"]
    lines = [f'{memory["id"]} [{_tag(memory)}] {memory["text"]}']
    if result["sources"]:
        for source in result["sources"]:
            lines.append(f'source {source["id"]}: {source["text"]}')
    else:
        lines.append("sources: none")
    for step in result["history"]:
        lines.append(
            f'{step["seq"]}. {step["from_state"]} -> {step["to_state"]}: '
            f'{step["reason"]}'
        )
    return "\n".join(lines)


def _verify_reply_summary(result: dict) -> str:
    """One line per finding, for the MCP text fallback."""
    lines = [f"{f['verdict']}: {f['message']}" for f in result["findings"]]
    if not lines:
        return "No findings: the draft holds with the memory."
    return "\n".join(lines)


# ---------------------------------------------------------------- results


def _ok(payload: dict[str, Any], summary: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=summary)],
        structured_content=payload,
    )


def _error(message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        is_error=True,
    )


# --------------------------------------------------------------- factory


def create_server(db_path: str, docs_root: str | None = None) -> MCPServer:
    """Build the LMNL MCP server backed by the directory store at ``db_path``.

    When ``docs_root`` is given, document evidence must cite a file inside
    it and quote an exact excerpt from it; the server verifies both.
    """
    worker = _MemoryWorker(db_path, docs_root)

    @asynccontextmanager
    async def lifespan(_server: MCPServer):
        try:
            yield None
        finally:
            await worker.close()

    server = MCPServer(name="lmnl", instructions=INSTRUCTIONS, lifespan=lifespan)

    @server.tool()
    async def remember(
        text: Annotated[
            str,
            Field(
                description=(
                    "The memory to store, as one clear sentence. Repeating the "
                    "same text counts a repetition; it never changes the state."
                )
            ),
        ],
        state: Annotated[str, Field(description=_STATE_HELP)] = "assumption",
        evidence: Annotated[
            list[dict[str, Any]] | None, Field(description=_EVIDENCE_HELP)
        ] = None,
        subject: Annotated[
            str | None,
            Field(
                description=(
                    "Subject of a keyed claim, for example 'payments database'. "
                    "Give subject, predicate and value together or not at all."
                )
            ),
        ] = None,
        predicate: Annotated[
            str | None,
            Field(description="Predicate of a keyed claim, for example 'is'."),
        ] = None,
        value: Annotated[
            str | None,
            Field(description="Value of a keyed claim, for example 'Postgres 16'."),
        ] = None,
        derived_from: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Ids of the memories this one is derived from. Required for "
                    "the derived state; such a memory is grounded only while "
                    "its sources are."
                )
            ),
        ] = None,
        supersedes: Annotated[
            str | None,
            Field(
                description=(
                    "Id of an established memory this new memory replaces. "
                    "Requires a non-empty reason."
                )
            ),
        ] = None,
        reason: Annotated[
            str | None,
            Field(description="Why the superseded memory is being replaced."),
        ] = None,
        title: Annotated[
            str | None,
            Field(
                description=(
                    "One-line brief of what this memory is about, without its "
                    "value (e.g. 'deploy day preference'). Shown in the memory "
                    "index."
                )
            ),
        ] = None,
    ) -> CallToolResult:
        """Store a memory or count a repetition.

        Generated evidence (anything the model wrote) never establishes a
        memory. Only a document or an observation can. A repetition of known
        text never changes its state.
        """
        try:
            result = await worker.call_tool(
                "remember",
                text=text,
                state=state,
                evidence=evidence,
                subject=subject,
                predicate=predicate,
                value=value,
                derived_from=derived_from,
                supersedes=supersedes,
                reason=reason,
                title=title,
            )
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, _remember_summary(result))

    @server.tool()
    async def check(
        subject: Annotated[
            str, Field(description="Subject of the claim, for example 'payments database'.")
        ],
        predicate: Annotated[
            str, Field(description="Predicate of the claim, for example 'is'.")
        ],
        value: Annotated[
            str, Field(description="The value you are about to state as true.")
        ],
    ) -> CallToolResult:
        """Check a keyed claim before you state it.

        Call this before asserting a fact about the user's world. SUPPORTED
        means a grounded memory agrees. CONTRADICTED means a grounded memory
        says something else: do not state the claim. UNGROUNDED and UNKNOWN
        mean there is no established answer: present the claim as unverified.
        """
        try:
            result = await worker.call(
                "check", subject=subject, predicate=predicate, value=value
            )
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, _check_summary(result))

    @server.tool()
    async def recall(
        query: Annotated[
            str, Field(description="Words to search for in memory text.")
        ],
        limit: Annotated[
            int, Field(description="Maximum number of results, from 1 to 50.")
        ] = 10,
        include_superseded: Annotated[
            bool,
            Field(description="Include memories that have been superseded."),
        ] = False,
    ) -> CallToolResult:
        """Search memory by text.

        Only results with fact: true are facts. Other results are assumptions,
        unverified claims, or history.
        """
        try:
            results = await worker.call_tool(
                "recall",
                query=query,
                limit=limit,
                include_superseded=include_superseded,
            )
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(results, _recall_summary(results["results"]))

    @server.tool()
    async def fuzzy_recall(
        query: Annotated[
            str, Field(description="Words to search for, typos and partial words allowed.")
        ],
        limit: Annotated[
            int, Field(description="Maximum number of results, from 1 to 50.")
        ] = 10,
        include_superseded: Annotated[
            bool,
            Field(description="Include memories that have been superseded."),
        ] = False,
    ) -> CallToolResult:
        """Typo-tolerant search. Use when recall finds nothing."""
        try:
            results = await worker.call_tool(
                "fuzzy_recall",
                query=query,
                limit=limit,
                include_superseded=include_superseded,
            )
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(results, _recall_summary(results["results"]))

    @server.tool()
    async def attach_evidence(
        memory_id: Annotated[
            str, Field(description="Id of the memory, for example 'm-3'.")
        ],
        kind: Annotated[
            str,
            Field(
                description=(
                    "Evidence kind: document, observation or generated. "
                    "Generated evidence never establishes a memory."
                )
            ),
        ],
        ref: Annotated[
            str,
            Field(
                description=(
                    "Non-empty source reference, for example "
                    "'docs/adr-007.md' or 'chat:turn-12'. For document "
                    "evidence the path must be relative to the project and "
                    "the file must exist."
                )
            ),
        ],
        supports: Annotated[
            bool,
            Field(description="True if the source supports the memory, false if it refutes it."),
        ] = True,
        excerpt: Annotated[
            str,
            Field(
                description=(
                    "Optional quoted excerpt from the source. For document "
                    "evidence it must match the file exactly; the server "
                    "checks it."
                )
            ),
        ] = "",
    ) -> CallToolResult:
        """Attach one piece of evidence to an existing memory.

        This is how an assumption becomes established: attach a document or
        observation that supports it. Evidence only counts when it is real.
        """
        try:
            result = await worker.call_tool(
                "attach_evidence",
                memory_id=memory_id,
                kind=kind,
                ref=ref,
                supports=supports,
                excerpt=excerpt,
            )
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, _attach_summary(result))

    @server.tool()
    async def index() -> CallToolResult:
        """Table of contents of memory: subjects, predicates and memory ids, without values.

        Call at the start of a task, then recall or check what you need.
        """
        try:
            result = await worker.call_tool("index")
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, result["index"])

    @server.tool()
    async def explain(
        memory_id: Annotated[
            str, Field(description="Id of the memory, for example 'm-3'.")
        ],
    ) -> CallToolResult:
        """Show everything stored about one memory.

        Returns the memory itself, its evidence, every state transition in its
        history, its sources and dependents, and the checks that cited it.
        """
        try:
            result = await worker.call_tool("explain", memory_id=memory_id)
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, _explain_summary(result))

    @server.tool()
    async def verify_reply(
        text: Annotated[
            str,
            Field(description="The draft reply to check, as text."),
        ],
    ) -> CallToolResult:
        """Check a draft reply before sending it. Returns the claims in it
        that memory contradicts or cannot ground. If ok is false, fix the
        reply: state what memory holds and cite its source."""
        try:
            result = await worker.call_tool("verify_reply", text=text)
        except rules.RuleError as exc:
            return _error(str(exc))
        return _ok(result, _verify_reply_summary(result))

    @server.resource(
        "lmnl://index",
        name="index",
        title="LMNL memory index",
        description=(
            "Table of contents of memory: subjects, predicates and memory "
            "ids, without values."
        ),
        mime_type="text/plain",
    )
    async def _index_resource() -> str:
        return (await worker.call_tool("index"))["index"]

    return server


def main(argv: list[str] | None = None) -> None:
    """Run the LMNL MCP server over stdio."""
    parser = argparse.ArgumentParser(
        prog="lmnl-mcp",
        description="LMNL memory MCP server (stdio transport).",
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Path to the memory directory store (created if missing).",
    )
    parser.add_argument(
        "--docs-root",
        default=None,
        help="Directory to verify document evidence against. Defaults to "
        "the current working directory; pass --no-verify-documents to turn "
        "verification off.",
    )
    parser.add_argument(
        "--no-verify-documents",
        action="store_true",
        help="Do not verify document evidence. Document evidence is "
        "verified against --docs-root when verification is on.",
    )
    args = parser.parse_args(argv)
    docs_root = None
    if not args.no_verify_documents:
        docs_root = (
            args.docs_root if args.docs_root is not None else str(Path.cwd())
        )
    create_server(args.db, docs_root=docs_root).run("stdio")


if __name__ == "__main__":
    main()
