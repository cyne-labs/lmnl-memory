/**
 * LMNL extension for pi: memory tools, the memory index and the reply gate.
 *
 * Load with `pi -e integrations/pi/lmnl.ts`, or copy to `.pi/extensions/`.
 * Contains no memory logic: every call goes through `python -m lmnl.cli`.
 *
 * Settings (env): LMNL_PYTHON, LMNL_DB, LMNL_DOCS_ROOT.
 */

import { existsSync } from "node:fs";
import { resolve } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const GATE_PREFIX = "LMNL gate:";

export default function (pi: ExtensionAPI) {
	const cwd = process.cwd();
	const python =
		process.env.LMNL_PYTHON ??
		[".venv/Scripts/python", ".venv/Scripts/python.exe", ".venv/bin/python"].find(
			(p) => existsSync(resolve(cwd, p)),
		) ??
		".venv/Scripts/python";
	const db = process.env.LMNL_DB ?? "data/lmnl-db";
	const docsRoot = process.env.LMNL_DOCS_ROOT ?? cwd;

	let queue: Promise<unknown> = Promise.resolve();

	/** Run one lmnl.cli tool. pi.exec has no stdin option, so the JSON
	 * arguments go as the JSON argument. Returns stdout and the exit code.
	 * Calls run one at a time because only one process can hold the store lock. */
	async function cli(tool: string, args: Record<string, unknown> = {}, signal?: AbortSignal) {
		const run = () =>
			pi.exec(
				python,
				["-m", "lmnl.cli", "--db", db, "--docs-root", docsRoot, tool, JSON.stringify(args)],
				{ signal, timeout: 60000, cwd },
			).then((result) => {
				const out = (result.stdout || "").trim() || (result.stderr || "").trim();
				return { text: out, code: result.code };
			});
		const p = queue.then(run, run);
		queue = p.catch(() => undefined);
		return p;
	}

	function field(tool: string, key: string): Promise<string> {
		return cli(tool).then((r) => {
			try {
				return String(JSON.parse(r.text)[key] ?? "");
			} catch {
				return "";
			}
		});
	}

	function register(
		tool: string,
		description: string,
		parameters: ReturnType<typeof Type.Object>,
	) {
		pi.registerTool({
			name: `lmnl_${tool}`,
			label: `LMNL ${tool}`,
			description,
			promptSnippet: description,
			parameters,
			async execute(_id, params, signal) {
				const r = await cli(tool, params as Record<string, unknown>, signal);
				return {
					content: [{ type: "text", text: r.text }],
					details: { exitCode: r.code },
				};
			},
		});
	}

	const S = (description: string) => Type.String({ description });
	const evidence = Type.Array(
		Type.Object({
			kind: S("document, observation or generated. Generated never establishes a memory."),
			ref: S("Non-empty source reference, e.g. 'docs/adr-007.md' or 'chat:turn-12'."),
			supports: Type.Optional(Type.Boolean()),
			excerpt: Type.Optional(S("Exact quote from the source (checked for documents).")),
		}),
	);

	register(
		"remember",
		"Store a memory or count a repetition. Generated evidence never establishes a memory; only a document or an observation can.",
		Type.Object({
			text: S("The memory to store, as one clear sentence."),
			state: Type.Optional(S("State of the memory; default assumption.")),
			evidence: Type.Optional(evidence),
			subject: Type.Optional(S("Subject of a keyed claim. Give subject, predicate and value together or not at all.")),
			predicate: Type.Optional(S("Predicate of a keyed claim, e.g. 'is'.")),
			value: Type.Optional(S("Value of a keyed claim, e.g. 'Postgres 16'.")),
			derived_from: Type.Optional(Type.Array(Type.String())),
			supersedes: Type.Optional(S("Id of an established memory this one replaces. Requires a reason.")),
			reason: Type.Optional(S("Why the superseded memory is being replaced.")),
			title: Type.Optional(S("One-line brief of the memory, without its value. Shown in the index.")),
		}),
	);
	register(
		"check",
		"Check a keyed claim before you state it. SUPPORTED: a grounded memory agrees. CONTRADICTED: do not state it. UNGROUNDED or UNKNOWN: present it as unverified.",
		Type.Object({
			subject: S("Subject of the claim, e.g. 'payments database'."),
			predicate: S("Predicate of the claim, e.g. 'is'."),
			value: S("The value you are about to state as true."),
		}),
	);
	register(
		"recall",
		"Search memory by text. Only results with fact: true are facts.",
		Type.Object({
			query: S("Words to search for in memory text."),
			limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
			include_superseded: Type.Optional(Type.Boolean()),
		}),
	);
	register(
		"fuzzy_recall",
		"Typo-tolerant search. Use when recall finds nothing.",
		Type.Object({
			query: S("Words to search for, typos and partial words allowed."),
			limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
			include_superseded: Type.Optional(Type.Boolean()),
		}),
	);
	register(
		"attach_evidence",
		"Attach one piece of evidence to an existing memory. A document or observation can establish an assumption.",
		Type.Object({
			memory_id: S("Id of the memory, e.g. 'm-3'."),
			kind: S("document, observation or generated."),
			ref: S("Non-empty source reference."),
			supports: Type.Optional(Type.Boolean()),
			excerpt: Type.Optional(S("Exact quote from the source.")),
		}),
	);
	register(
		"explain",
		"Show everything stored about one memory: evidence, history, sources, dependents and citing checks.",
		Type.Object({ memory_id: S("Id of the memory, e.g. 'm-3'.") }),
	);
	register(
		"index",
		"Table of contents of memory: subjects, predicates and memory ids, without values.",
		Type.Object({}),
	);
	register(
		"verify_reply",
		"Check a draft reply before sending it. If ok is false, fix the reply: state what memory holds and cite its source.",
		Type.Object({ text: S("The draft reply, as text.") }),
	);

	// Rules and index go into the system prompt, fetched once.
	let preamble: Promise<string> | undefined;
	function getPreamble(): Promise<string> {
		preamble ??= (async () => {
			const rules = (await field("instructions", "instructions")).replace(
				/`(remember|check|recall|fuzzy_recall|attach_evidence|explain|index|verify_reply)`/g,
				"`lmnl_$1`",
			);
			const index = await field("index", "index");
			return [rules, index].filter(Boolean).join("\n\n");
		})();
		return preamble;
	}

	// The gate runs at most once per assistant message, and the
	// correction it triggers is not gated again.
	const gated = new Set<string>();
	let correcting = false;

	pi.on("before_agent_start", async (event) => {
		correcting = event.prompt.startsWith(GATE_PREFIX);
		const text = await getPreamble();
		if (!text) return;
		return { systemPrompt: `${event.systemPrompt}\n\n${text}` };
	});

	pi.on("agent_end", async (event) => {
		if (correcting) return;
		const messages = event.messages as Array<{ role?: string; content?: unknown; timestamp?: number }>;
		const last = [...messages].reverse().find((m) => m.role === "assistant");
		if (!last) return;
		const reply = Array.isArray(last.content)
			? last.content
					.filter((b: { type?: string }) => b?.type === "text")
					.map((b: { text?: string }) => b.text ?? "")
					.join("\n")
			: typeof last.content === "string"
				? last.content
				: "";
		if (!reply.trim()) return;
		const id = `${last.timestamp ?? ""}:${reply}`;
		if (gated.has(id)) return;
		gated.add(id);

		const r = await cli("verify_reply", { text: reply });
		if (r.code !== 1) return; // 0 clean, anything else: never block
		let findings: Array<{ verdict: string; message: string }> = [];
		try {
			findings = JSON.parse(r.text).findings ?? [];
		} catch {
			return;
		}
		const bad = findings.filter((f) => f.verdict === "CONTRADICTED");
		if (bad.length === 0) return;
		pi.sendUserMessage(
			`${GATE_PREFIX} ${bad.map((f) => f.message).join("; ")} Correct your reply: state what memory holds and cite the source.`,
			{ deliverAs: "followUp" },
		);
	});
}
