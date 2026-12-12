import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import aiTaskBridge, {
	buildReviewerPrompt,
	findAutobuildScript,
	resolvePiCommand,
	runAutobuild,
	runHeadlessReviewer,
} from "./ai-task-bridge.ts";

function withTempDir(fn) {
	const dir = mkdtempSync(join(tmpdir(), "ai-task-bridge-test-"));
	return Promise.resolve()
		.then(() => fn(dir))
		.finally(() => rmSync(dir, { recursive: true, force: true }));
}

test("findAutobuildScript respects ASTGRAPH_AUTOBUILD_SCRIPT override", async () => {
	await withTempDir((dir) => {
		const fake = join(dir, "autobuild.sh");
		writeFileSync(fake, "#!/usr/bin/env bash\nexit 0\n");
		const found = findAutobuildScript({ ASTGRAPH_AUTOBUILD_SCRIPT: fake }, dir, dir);
		assert.equal(found, fake);
	});
});

test("runAutobuild extracts hookSpecificOutput.additionalContext and passes CLAUDE_PROJECT_DIR", async () => {
	await withTempDir(async (dir) => {
		const script = join(dir, "autobuild.sh");
		writeFileSync(
			script,
			`#!/usr/bin/env bash
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"Graph ready for %s"}}\\n' "$CLAUDE_PROJECT_DIR"
`,
		);
		chmodSync(script, 0o755);

		const ctx = await runAutobuild(dir, {
			env: { ...process.env, ASTGRAPH_AUTOBUILD_SCRIPT: script },
		});
		assert.equal(ctx, `Graph ready for ${dir}`);
	});
});

test("runAutobuild returns null when ASTGRAPH_AUTOBUILD=0 or script fails", async () => {
	await withTempDir(async (dir) => {
		const okScript = join(dir, "ok.sh");
		writeFileSync(okScript, '#!/usr/bin/env bash\necho \'{"hookSpecificOutput":{"additionalContext":"hi"}}\'\n');
		chmodSync(okScript, 0o755);

		const disabled = await runAutobuild(dir, {
			env: { ...process.env, ASTGRAPH_AUTOBUILD: "0", ASTGRAPH_AUTOBUILD_SCRIPT: okScript },
		});
		assert.equal(disabled, null);

		const badScript = join(dir, "bad.sh");
		writeFileSync(badScript, "#!/usr/bin/env bash\nexit 1\n");
		chmodSync(badScript, 0o755);

		const failed = await runAutobuild(dir, {
			env: { ...process.env, ASTGRAPH_AUTOBUILD_SCRIPT: badScript },
		});
		assert.equal(failed, null);
	});
});

test("resolvePiCommand prioritizes PI_BIN, then cli.js/cli.ts argv[1] (with execArgv), then pi", async () => {
	await withTempDir((dir) => {
		const fakeCli = join(dir, "cli.js");
		const fakeTsCli = join(dir, "cli.ts");
		writeFileSync(fakeCli, "");
		writeFileSync(fakeTsCli, "");

		assert.deepEqual(resolvePiCommand({ PI_BIN: "/custom/pi" }, "/usr/bin/node", ["node", fakeCli], []), {
			cmd: "/custom/pi",
			prefixArgs: [],
		});
		assert.deepEqual(resolvePiCommand({}, "/usr/bin/node", ["node", fakeCli], []), {
			cmd: "/usr/bin/node",
			prefixArgs: [fakeCli],
		});
		assert.deepEqual(
			resolvePiCommand({}, "/usr/bin/node", ["node", fakeTsCli], ["--import", "file:///resolver.ts"]),
			{
				cmd: "/usr/bin/node",
				prefixArgs: ["--import", "file:///resolver.ts", fakeTsCli],
			},
		);
		assert.deepEqual(resolvePiCommand({}, "/usr/bin/node", ["node", "/tmp/not-pi-test.mjs"], []), {
			cmd: "pi",
			prefixArgs: [],
		});
	});
});

test("runHeadlessReviewer invokes mock PI_BIN with read-only flags and returns stdout", async () => {
	await withTempDir(async (dir) => {
		const instr = join(dir, "task.md");
		writeFileSync(instr, "# Task\n\nDo X.\n");

		const mockPi = join(dir, "mock-pi.sh");
		writeFileSync(
			mockPi,
			`#!/usr/bin/env bash
printf 'ARGS:%s\\n' "$*"
printf 'AUTOBUILD:%s\\n' "$ASTGRAPH_AUTOBUILD"
echo "complete"
`,
		);
		chmodSync(mockPi, 0o755);

		const res = await runHeadlessReviewer({
			instructionsPath: instr,
			checkouts: [join(dir, "repo-a")],
			notes: "check unit tests",
			cwd: dir,
			provider: "google-ai-ultra",
			model: "gemini-4-neon",
			env: { ...process.env, PI_BIN: mockPi },
		});

		assert.equal(res.exitCode, 0);
		assert.match(res.text, /--no-session --no-extensions --tools read,bash/);
		assert.match(res.text, /--provider google-ai-ultra --model gemini-4-neon/);
		assert.match(res.text, /AUTOBUILD:0/);
		assert.match(res.text, /complete$/);
	});
});

test("runHeadlessReviewer rejects missing/directory instructions, ignores invalid timeout env, and handles AbortSignal", async () => {
	await withTempDir(async (dir) => {
		await assert.rejects(
			() => runHeadlessReviewer({ instructionsPath: join(dir, "missing.md"), cwd: dir }),
			/Instructions file not found/,
		);
		await assert.rejects(
			() => runHeadlessReviewer({ instructionsPath: dir, cwd: dir }),
			/Instructions file not found/,
		);

		const instr = join(dir, "task.md");
		writeFileSync(instr, "# Task\n");
		const okPi = join(dir, "ok-pi.sh");
		writeFileSync(okPi, "#!/usr/bin/env bash\nsleep 0.05\necho ok\n");
		chmodSync(okPi, 0o755);

		const res = await runHeadlessReviewer({
			instructionsPath: instr,
			cwd: dir,
			env: { ...process.env, PI_BIN: okPi, PI_REVIEW_TIMEOUT_MS: "not-a-number" },
		});
		assert.equal(res.exitCode, 0);
		assert.equal(res.text, "ok");

		const slowPi = join(dir, "slow-pi.sh");
		writeFileSync(slowPi, "#!/usr/bin/env bash\nexec sleep 10\n");
		chmodSync(slowPi, 0o755);

		const ac = new AbortController();
		setTimeout(() => ac.abort(), 50);
		await assert.rejects(
			() =>
				runHeadlessReviewer({
					instructionsPath: instr,
					cwd: dir,
					signal: ac.signal,
					env: { ...process.env, PI_BIN: slowPi },
				}),
			/aborted/,
		);
	});
});

test("aiTaskBridge wires session_start, before_agent_start, session_shutdown, and spawn_reviewer tool", async () => {
	await withTempDir(async (dir) => {
		const script = join(dir, "autobuild.sh");
		writeFileSync(
			script,
			'#!/usr/bin/env bash\necho \'{"hookSpecificOutput":{"additionalContext":"Code graph: being built"}}\'\n',
		);
		chmodSync(script, 0o755);

		const instr = join(dir, "req.md");
		writeFileSync(instr, "# Req\n");
		const mockPi = join(dir, "mock-pi.sh");
		writeFileSync(mockPi, '#!/usr/bin/env bash\necho "complete"\n');
		chmodSync(mockPi, 0o755);

		const handlers = new Map();
		const tools = new Map();
		const fakePi = {
			on(name, fn) {
				handlers.set(name, fn);
			},
			registerTool(def) {
				tools.set(def.name, def);
			},
		};

		const origScript = process.env.ASTGRAPH_AUTOBUILD_SCRIPT;
		const origPiBin = process.env.PI_BIN;
		process.env.ASTGRAPH_AUTOBUILD_SCRIPT = script;
		process.env.PI_BIN = mockPi;
		try {
			aiTaskBridge(fakePi);
			assert.ok(tools.has("spawn_reviewer"));

			await handlers.get("session_start")({ reason: "startup" }, { cwd: dir });
			const eventWithOptions = { systemPrompt: "BASE", systemPromptOptions: { sections: {} } };
			const sectionRes = await handlers.get("before_agent_start")(eventWithOptions);
			assert.equal(sectionRes, undefined);
			assert.equal(eventWithOptions.systemPromptOptions.sections.code_graph, "Code graph: being built");

			const modified = await handlers.get("before_agent_start")({ systemPrompt: "BASE" });
			assert.equal(modified.systemPrompt, "BASE\n\nCode graph: being built");

			const toolRes = await tools
				.get("spawn_reviewer")
				.execute("id-1", { instructionsPath: instr }, undefined, undefined, {
					cwd: dir,
					model: { provider: "p", id: "m" },
				});
			assert.equal(toolRes.content[0].text, "complete");

			await handlers.get("session_shutdown")({ reason: "quit" }, { cwd: dir });
			const afterShutdown = await handlers.get("before_agent_start")({ systemPrompt: "BASE" });
			assert.equal(afterShutdown, undefined);
		} finally {
			if (origScript === undefined) delete process.env.ASTGRAPH_AUTOBUILD_SCRIPT;
			else process.env.ASTGRAPH_AUTOBUILD_SCRIPT = origScript;
			if (origPiBin === undefined) delete process.env.PI_BIN;
			else process.env.PI_BIN = origPiBin;
		}
	});
});

test("buildReviewerPrompt includes instructions, checkouts, and table verdict rule", () => {
	const prompt = buildReviewerPrompt("/w/.ai/instructions/x.md", ["/w/.tasks/2026-x/r"], "extra", "/w");
	assert.match(prompt, /Instructions file: \/w\/\.ai\/instructions\/x\.md/);
	assert.match(prompt, /- \/w\/\.tasks\/2026-x\/r/);
	assert.match(prompt, /extra/);
	assert.match(prompt, /complete/);
});
