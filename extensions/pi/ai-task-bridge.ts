import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFile, spawn } from "node:child_process";
import { existsSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_AUTOBUILD_TIMEOUT_MS = 10_000;
const DEFAULT_REVIEW_TIMEOUT_MS = 300_000;

export function findAutobuildScript(
	env: NodeJS.ProcessEnv = process.env,
	homeDir: string = homedir(),
	extDir: string = dirname(fileURLToPath(import.meta.url)),
): string | null {
	const candidates = [
		env.ASTGRAPH_AUTOBUILD_SCRIPT,
		join(homeDir, ".agents", "skills", "code-graph", "scripts", "autobuild.sh"),
		join(homeDir, ".gemini", "config", "skills", "code-graph", "scripts", "autobuild.sh"),
		resolve(extDir, "..", "..", "skills", "code-graph", "scripts", "autobuild.sh"),
	].filter((p): p is string => Boolean(p));

	for (const candidate of candidates) {
		if (existsSync(candidate)) return candidate;
	}
	return null;
}

export async function runAutobuild(
	cwd: string,
	opts: {
		env?: NodeJS.ProcessEnv;
		homeDir?: string;
		extDir?: string;
		timeoutMs?: number;
	} = {},
): Promise<string | null> {
	const env = opts.env ?? process.env;
	if (env.ASTGRAPH_AUTOBUILD === "0") return null;

	const script = findAutobuildScript(env, opts.homeDir, opts.extDir);
	if (!script) return null;

	return new Promise((resolvePromise) => {
		execFile(
			script,
			[],
			{
				cwd,
				env: { ...env, CLAUDE_PROJECT_DIR: cwd },
				timeout: opts.timeoutMs ?? DEFAULT_AUTOBUILD_TIMEOUT_MS,
				maxBuffer: 1024 * 1024,
			},
			(err, stdout) => {
				if (err || !stdout) {
					resolvePromise(null);
					return;
				}
				try {
					const parsed = JSON.parse(stdout.trim()) as {
						hookSpecificOutput?: { additionalContext?: unknown };
					};
					const ctxText = parsed?.hookSpecificOutput?.additionalContext;
					resolvePromise(typeof ctxText === "string" && ctxText.trim() ? ctxText : null);
				} catch {
					resolvePromise(null);
				}
			},
		);
	});
}

export function resolvePiCommand(
	env: NodeJS.ProcessEnv = process.env,
	execPath: string = process.execPath,
	argv: string[] = process.argv,
	execArgv: string[] = process.execArgv,
): { cmd: string; prefixArgs: string[] } {
	if (env.PI_BIN && env.PI_BIN.trim()) {
		return { cmd: env.PI_BIN.trim(), prefixArgs: [] };
	}
	const entry = argv[1];
	if (entry && existsSync(entry) && /(?:^|\/)(?:cli\.(?:js|ts)|pi)$/.test(entry)) {
		return { cmd: execPath, prefixArgs: [...execArgv, entry] };
	}
	return { cmd: "pi", prefixArgs: [] };
}

export function buildReviewerPrompt(
	instructionsPath: string,
	checkouts: string[] | undefined,
	notes: string | undefined,
	cwd: string,
): string {
	const targetLines =
		checkouts && checkouts.length > 0
			? `Checkouts to review:\n${checkouts.map((c) => `- ${c}`).join("\n")}`
			: `Working directory: ${cwd}`;
	const extraNotes = notes && notes.trim() ? `\nAdditional context:\n${notes.trim()}\n` : "";

	return [
		"Adopt the task-reviewer persona (read-only requirements review).",
		`Instructions file: ${instructionsPath}`,
		targetLines,
		extraNotes,
		"Procedure:",
		"1. Read the instructions file and extract a checklist of every requirement, named command/case, example, exact message, and decision (quote each item).",
		"2. Inspect git status and git diff in each checkout (or inspect the task docs if there are no checkouts). Never edit files or commit.",
		"3. For each checklist item, classify it as covered (code file:line + test name), code, no test, missing, or contradicted.",
		"4. Run only targeted read-only checks if needed to settle a doubt.",
		"5. Reply ONLY with a Markdown table (Item | Status | Evidence) followed by one final line: 'complete' or 'N to fix: <items>'.",
	]
		.filter(Boolean)
		.join("\n");
}

function resolveTimeoutMs(explicit: number | undefined, envValue: string | undefined): number {
	if (typeof explicit === "number" && Number.isFinite(explicit) && explicit > 0) {
		return explicit;
	}
	if (envValue !== undefined && envValue.trim() !== "") {
		const parsed = Number(envValue);
		if (Number.isFinite(parsed) && parsed > 0) return parsed;
	}
	return DEFAULT_REVIEW_TIMEOUT_MS;
}

export async function runHeadlessReviewer(opts: {
	instructionsPath: string;
	checkouts?: string[];
	notes?: string;
	cwd: string;
	provider?: string;
	model?: string;
	signal?: AbortSignal;
	env?: NodeJS.ProcessEnv;
	timeoutMs?: number;
}): Promise<{ text: string; exitCode: number; stderr: string }> {
	const env = opts.env ?? process.env;
	const resolvedInstructions = resolve(opts.cwd, opts.instructionsPath);
	let isFile = false;
	try {
		isFile = statSync(resolvedInstructions).isFile();
	} catch {
		isFile = false;
	}
	if (!isFile) {
		throw new Error(`Instructions file not found: ${resolvedInstructions}`);
	}

	const { cmd, prefixArgs } = resolvePiCommand(env);
	const args = [...prefixArgs, "--no-session", "--no-extensions", "--tools", "read,bash"];

	const provider = env.PI_REVIEW_PROVIDER || opts.provider;
	const model = env.PI_REVIEW_MODEL || opts.model;
	if (provider) args.push("--provider", provider);
	if (model) args.push("--model", model);

	const prompt = buildReviewerPrompt(resolvedInstructions, opts.checkouts, opts.notes, opts.cwd);
	args.push("-p", prompt);

	const timeoutMs = resolveTimeoutMs(opts.timeoutMs, env.PI_REVIEW_TIMEOUT_MS);

	return new Promise((resolvePromise, rejectPromise) => {
		const child = spawn(cmd, args, {
			cwd: opts.cwd,
			env: { ...env, ASTGRAPH_AUTOBUILD: "0" },
			stdio: ["ignore", "pipe", "pipe"],
		});

		let stdout = "";
		let stderr = "";
		let settled = false;

		const finish = (fn: () => void) => {
			if (settled) return;
			settled = true;
			clearTimeout(timer);
			opts.signal?.removeEventListener("abort", onAbort);
			fn();
		};

		const terminateChild = () => {
			child.kill("SIGTERM");
			child.stdout.destroy();
			child.stderr.destroy();
		};

		const onAbort = () => {
			terminateChild();
			finish(() => rejectPromise(new Error("task-reviewer aborted")));
		};

		if (opts.signal) {
			if (opts.signal.aborted) {
				terminateChild();
				finish(() => rejectPromise(new Error("task-reviewer aborted")));
				return;
			}
			opts.signal.addEventListener("abort", onAbort, { once: true });
		}

		const timer = setTimeout(() => {
			terminateChild();
			finish(() => rejectPromise(new Error(`task-reviewer timed out after ${timeoutMs}ms`)));
		}, timeoutMs);

		child.stdout.on("data", (chunk: Buffer) => {
			stdout += chunk.toString("utf8");
		});
		child.stderr.on("data", (chunk: Buffer) => {
			stderr += chunk.toString("utf8");
		});
		child.on("error", (err) => {
			finish(() => rejectPromise(err));
		});
		child.on("close", (code) => {
			finish(() =>
				resolvePromise({
					text: stdout.trim(),
					exitCode: code ?? 1,
					stderr: stderr.trim(),
				}),
			);
		});
	});
}

export default function aiTaskBridge(pi: ExtensionAPI) {
	let autobuildContext: string | null = null;

	// Pre-warm code-graph in the background on session start (same contract as Claude/Gemini hooks).
	pi.on("session_start", async (_event, ctx) => {
		autobuildContext = await runAutobuild(ctx.cwd);
	});

	// Attach autobuild context as a dedicated system prompt section so Pi's diffable
	// SystemPromptSections (and section-level prompt caching/patching) stay intact.
	pi.on("before_agent_start", async (event) => {
		if (!autobuildContext) return;
		if (event.systemPromptOptions) {
			event.systemPromptOptions.sections.code_graph = autobuildContext;
			return;
		}
		return {
			systemPrompt: `${event.systemPrompt}\n\n${autobuildContext}`,
		};
	});

	pi.on("session_shutdown", async () => {
		autobuildContext = null;
	});

	// Fresh-context read-only task-reviewer sub-invocation.
	pi.registerTool({
		name: "spawn_reviewer",
		label: "Task Reviewer",
		description:
			"Spawn a fresh-context, read-only Pi task-reviewer subprocess to check every requirement in an ai-task instructions file against the finished diff/docs.",
		// Plain JSON Schema: Pi validates tool schemas with @earendil-works/pi-schema directly,
		// avoiding any runtime dependency on typebox outside Pi's extension loader.
		parameters: {
			type: "object",
			properties: {
				instructionsPath: {
					type: "string",
					description: "Path to the task instructions file (e.g. .ai/instructions/<slug>.md)",
				},
				checkouts: {
					type: "array",
					items: { type: "string", description: "Path to a task checkout directory" },
					description: "Task checkout directories to review (e.g. ['.tasks/<id>/<repo>'])",
				},
				notes: {
					type: "string",
					description: "Optional extra context (e.g. docs path for no-repo tasks)",
				},
			},
			required: ["instructionsPath"],
		} as unknown as Parameters<ExtensionAPI["registerTool"]>[0]["parameters"],
		async execute(_toolCallId, rawParams, signal, _onUpdate, ctx) {
			const params = rawParams as {
				instructionsPath: string;
				checkouts?: string[];
				notes?: string;
			};
			const res = await runHeadlessReviewer({
				instructionsPath: params.instructionsPath,
				checkouts: params.checkouts,
				notes: params.notes,
				cwd: ctx.cwd,
				provider: ctx.model?.provider,
				model: ctx.model?.id,
				signal,
			});

			if (res.exitCode !== 0) {
				const detail = res.stderr || res.text || `exit code ${res.exitCode}`;
				throw new Error(`task-reviewer failed (exit ${res.exitCode}): ${detail}`);
			}

			return {
				content: [{ type: "text", text: res.text || "(no output from task-reviewer)" }],
				details: { exitCode: res.exitCode },
			};
		},
	});
}
