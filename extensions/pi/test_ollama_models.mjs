import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import ollamaModelsExtension, {
	DEFAULT_CONTEXT_WINDOW,
	DEFAULT_DISCOVERY_TIMEOUT_MS,
	DEFAULT_OLLAMA_HOST,
	buildOllamaProviderConfig,
	createOllamaModelsExtension,
	discoverOllamaModels,
	extractNativeContextLength,
	inferInputModalities,
	inferReasoning,
	normalizeOllamaHost,
	parseNumCtx,
	resolveContextWindow,
	resolveDiscoveryTimeoutMs,
	resolveIncludeNoTools,
	supportsTools,
	toProviderModelConfig,
} from "./ollama-models.ts";

async function withMockServer(handler, fn) {
	const server = createServer(handler);
	await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
	const addr = server.address();
	const url = `http://127.0.0.1:${addr.port}`;
	try {
		return await fn(url, server);
	} finally {
		await new Promise((resolve) => server.close(resolve));
	}
}

function makeFakePi() {
	const providers = [];
	const commands = new Map();
	return {
		providers,
		commands,
		pi: {
			registerProvider(name, config) {
				providers.push({ name, config });
			},
			registerCommand(name, options) {
				commands.set(name, options);
			},
		},
	};
}

test("normalizeOllamaHost handles defaults, bare host:port, and trailing slashes", () => {
	assert.equal(normalizeOllamaHost(undefined), DEFAULT_OLLAMA_HOST);
	assert.equal(normalizeOllamaHost(""), DEFAULT_OLLAMA_HOST);
	assert.equal(normalizeOllamaHost("   "), DEFAULT_OLLAMA_HOST);
	assert.equal(normalizeOllamaHost("http://localhost:11434/"), "http://localhost:11434");
	assert.equal(normalizeOllamaHost("https://ollama.internal:11434///"), "https://ollama.internal:11434");
	assert.equal(normalizeOllamaHost("127.0.0.1:11434"), "http://127.0.0.1:11434");
});

test("resolveDiscoveryTimeoutMs uses explicit value, env override, or 500ms default", () => {
	assert.equal(resolveDiscoveryTimeoutMs(undefined, undefined), DEFAULT_DISCOVERY_TIMEOUT_MS);
	assert.equal(resolveDiscoveryTimeoutMs(undefined, "250"), 250);
	assert.equal(resolveDiscoveryTimeoutMs(120, "250"), 120);
	assert.equal(resolveDiscoveryTimeoutMs(undefined, "0"), DEFAULT_DISCOVERY_TIMEOUT_MS);
	assert.equal(resolveDiscoveryTimeoutMs(undefined, "-10"), DEFAULT_DISCOVERY_TIMEOUT_MS);
	assert.equal(resolveDiscoveryTimeoutMs(undefined, "not-a-number"), DEFAULT_DISCOVERY_TIMEOUT_MS);
});

test("inferReasoning detects reasoning families and thinking capability without false positives", () => {
	const reasoningCases = [
		{ name: "gemma4:e4b-tuned" },
		{ name: "gemma4:e2b-inst2" },
		{ name: "qwen3:8b" },
		{ name: "qwen3:30b-a3b" },
		{ name: "deepseek-r1:14b" },
		{ name: "deepseek-r1-distill-qwen:7b" },
		{ name: "qwq:32b" },
		{ name: "o1:latest" },
		{ name: "o1-mini" },
		{ name: "o3-mini:latest" },
		{ name: "hf.co/unsloth/gemma4-e4b:q4" },
		{ name: "custom-model:latest", details: { family: "gemma4" } },
		{ name: "custom-thinker:latest", capabilities: ["completion", "thinking"] },
	];
	for (const entry of reasoningCases) {
		assert.equal(inferReasoning(entry), true, `expected reasoning=true for ${JSON.stringify(entry)}`);
	}

	const nonReasoningCases = [
		{ name: "gemma3:12b-tuned", details: { family: "gemma3" }, capabilities: ["completion", "vision"] },
		{ name: "llama3.1:8b", details: { family: "llama" } },
		{ name: "qwen2.5:7b", details: { family: "qwen2" } },
		{ name: "deepseek-coder:6.7b" },
		{ name: "mistral:7b" },
		{ name: "foo1:latest" },
		{ name: "audio3:latest" },
		{ name: "o10:latest" },
	];
	for (const entry of nonReasoningCases) {
		assert.equal(inferReasoning(entry), false, `expected reasoning=false for ${JSON.stringify(entry)}`);
	}
});

test("inferInputModalities and toProviderModelConfig map Ollama metadata cleanly", () => {
	assert.deepEqual(inferInputModalities({ name: "llama3:8b" }), ["text"]);
	assert.deepEqual(inferInputModalities({ name: "gemma4:e4b", capabilities: ["completion", "vision"] }), ["text", "image"]);
	assert.deepEqual(inferInputModalities({ name: "gemma3:12b", details: { families: ["gemma3", "clip"] } }), ["text", "image"]);

	const m = toProviderModelConfig(
		{
			name: "gemma4:e4b-tuned",
			details: { family: "gemma4", context_length: 131072 },
			capabilities: ["completion", "vision", "thinking"],
		},
		"http://localhost:11434",
	);
	assert.deepEqual(m, {
		id: "gemma4:e4b-tuned",
		name: "gemma4:e4b-tuned",
		api: "openai-completions",
		baseUrl: "http://localhost:11434/v1",
		reasoning: true,
		input: ["text", "image"],
		cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
		contextWindow: 131072,
		maxTokens: 16384,
	});

	const fallback = toProviderModelConfig({ model: "gemma3:12b-tuned" }, "http://localhost:11434");
	assert.equal(fallback.id, "gemma3:12b-tuned");
	assert.equal(fallback.contextWindow, DEFAULT_CONTEXT_WINDOW);
	assert.equal(fallback.reasoning, false);
	assert.equal(toProviderModelConfig({}, "http://localhost:11434"), null);
});

test("discoverOllamaModels queries /api/tags and registers all discovered models", async () => {
	const tagsPayload = {
		models: [
			{
				name: "gemma4:e4b-tuned",
				details: { family: "gemma4", context_length: 131072 },
				capabilities: ["completion", "vision", "tools", "thinking"],
			},
			{
				name: "gemma4:e2b-inst2",
				details: { family: "gemma4", context_length: 65536 },
			},
			{
				name: "gemma3:12b-tuned",
				details: { family: "gemma3", families: ["gemma3", "clip"], context_length: 131072 },
				capabilities: ["completion", "vision"],
			},
			{
				// duplicate should be ignored
				name: "gemma4:e4b-tuned",
			},
		],
	};

	await withMockServer(
		(req, res) => {
			if (req.url === "/api/tags" && req.method === "GET") {
				res.writeHead(200, { "Content-Type": "application/json" });
				res.end(JSON.stringify(tagsPayload));
				return;
			}
			res.writeHead(404);
			res.end();
		},
		async (url) => {
			const res = await discoverOllamaModels({ host: url, timeoutMs: 1000 });
			assert.equal(res.ok, true);
			assert.equal(res.host, url);
			// gemma3:12b-tuned explicitly omits "tools" in capabilities, so it is excluded by default.
			assert.equal(res.models.length, 2);
			assert.deepEqual(
				res.models.map((m) => [m.id, m.reasoning, m.baseUrl, m.api]),
				[
					["gemma4:e4b-tuned", true, `${url}/v1`, "openai-completions"],
					["gemma4:e2b-inst2", true, `${url}/v1`, "openai-completions"],
				],
			);
			for (const model of res.models) {
				assert.deepEqual(model.cost, { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 });
			}

			// With OLLAMA_INCLUDE_NO_TOOLS=1, gemma3:12b-tuned is included.
			const allRes = await discoverOllamaModels({
				host: url,
				timeoutMs: 1000,
				env: { OLLAMA_INCLUDE_NO_TOOLS: "1" },
			});
			assert.equal(allRes.ok, true);
			assert.deepEqual(
				allRes.models.map((m) => [m.id, m.reasoning]),
				[
					["gemma4:e4b-tuned", true],
					["gemma4:e2b-inst2", true],
					["gemma3:12b-tuned", false],
				],
			);

			const { pi, providers, commands } = makeFakePi();
			const ext = createOllamaModelsExtension({ env: { OLLAMA_HOST: url, OLLAMA_DISCOVERY_TIMEOUT_MS: "1000" } });
			await ext(pi);

			assert.equal(providers.length, 1);
			assert.equal(providers[0].name, "ollama");
			assert.equal(providers[0].config.baseUrl, `${url}/v1`);
			assert.equal(providers[0].config.api, "openai-completions");
			assert.equal(providers[0].config.apiKey, "ollama");
			assert.equal(providers[0].config.models.length, 2);
			assert.equal(commands.has("ollama-refresh"), true);
		},
	);
});

test("graceful timeout and offline fallback never blocks startup or throws", async () => {
	// 1. Timeout when server stalls past OLLAMA_DISCOVERY_TIMEOUT_MS
	await withMockServer(
		(_req, _res) => {
			// Intentionally never respond
		},
		async (url) => {
			const started = Date.now();
			const { pi, providers, commands } = makeFakePi();
			const ext = createOllamaModelsExtension({
				env: { OLLAMA_HOST: url, OLLAMA_DISCOVERY_TIMEOUT_MS: "80" },
			});
			await ext(pi);
			const elapsed = Date.now() - started;

			assert.ok(elapsed < 1000, `expected fast timeout fallback, took ${elapsed}ms`);
			assert.equal(providers.length, 1);
			assert.equal(providers[0].name, "ollama");
			assert.deepEqual(providers[0].config.models, []);
			assert.equal(commands.has("ollama-refresh"), true);
		},
	);

	// 2. Unreachable port (connection refused)
	const offline = await discoverOllamaModels({ host: "http://127.0.0.1:1", timeoutMs: 200 });
	assert.equal(offline.ok, false);
	assert.deepEqual(offline.models, []);
	assert.ok(offline.error);

	// 3. HTTP 500 error
	await withMockServer(
		(_req, res) => {
			res.writeHead(500, "Internal Error");
			res.end("boom");
		},
		async (url) => {
			const res = await discoverOllamaModels({ host: url, timeoutMs: 500 });
			assert.equal(res.ok, false);
			assert.match(res.error, /500/);
			assert.deepEqual(res.models, []);
		},
	);
});

test("/ollama-refresh and refreshModels pick up newly tuned models mid-session", async () => {
	let currentModels = [{ name: "gemma4:e4b-tuned", details: { family: "gemma4" } }];
	let online = true;

	await withMockServer(
		(req, res) => {
			if (!online) {
				res.writeHead(503, "Service Unavailable");
				res.end();
				return;
			}
			if (req.url === "/api/tags") {
				res.writeHead(200, { "Content-Type": "application/json" });
				res.end(JSON.stringify({ models: currentModels }));
				return;
			}
			res.writeHead(404);
			res.end();
		},
		async (url) => {
			const { pi, providers, commands } = makeFakePi();
			const ext = createOllamaModelsExtension({
				env: { OLLAMA_HOST: url, OLLAMA_DISCOVERY_TIMEOUT_MS: "500" },
			});
			await ext(pi);
			assert.deepEqual(providers[0].config.models.map((m) => m.id), ["gemma4:e4b-tuned"]);

			// Simulate tuning a new model mid-session
			currentModels = [
				{ name: "gemma4:e4b-tuned", details: { family: "gemma4" } },
				{ name: "gemma4:e2b-inst2", details: { family: "gemma4" } },
			];

			const notifications = [];
			const refreshCmd = commands.get("ollama-refresh");
			assert.ok(refreshCmd);
			await refreshCmd.handler("", {
				ui: {
					notify(msg, level) {
						notifications.push({ msg, level });
					},
				},
			});

			assert.equal(providers.length, 2);
			assert.deepEqual(
				providers[1].config.models.map((m) => m.id),
				["gemma4:e4b-tuned", "gemma4:e2b-inst2"],
			);
			assert.equal(notifications.length, 1);
			assert.equal(notifications[0].level, "info");
			assert.match(notifications[0].msg, /gemma4:e2b-inst2/);

			// Also verify ProviderConfig.refreshModels honors allowNetwork
			const cfg = buildOllamaProviderConfig(url, providers[0].config.models, { timeoutMs: 500 });
			const cached = await cfg.refreshModels({ allowNetwork: false, signal: AbortSignal.timeout(500) });
			assert.deepEqual(cached.map((m) => m.id), ["gemma4:e4b-tuned"]);
			const refreshed = await cfg.refreshModels({ allowNetwork: true, signal: AbortSignal.timeout(500) });
			assert.deepEqual(refreshed.map((m) => m.id), ["gemma4:e4b-tuned", "gemma4:e2b-inst2"]);

			// If Ollama goes offline mid-session, /ollama-refresh warns and does not wipe previous registration
			online = false;
			await refreshCmd.handler("", {
				ui: {
					notify(msg, level) {
						notifications.push({ msg, level });
					},
				},
			});
			assert.equal(providers.length, 2);
			assert.equal(notifications[1].level, "warning");
			assert.match(notifications[1].msg, /could not reach/);
		},
	);
});

test("default export respects process.env.OLLAMA_HOST", async () => {
	const origHost = process.env.OLLAMA_HOST;
	const origTimeout = process.env.OLLAMA_DISCOVERY_TIMEOUT_MS;
	await withMockServer(
		(_req, res) => {
			res.writeHead(200, { "Content-Type": "application/json" });
			res.end(JSON.stringify({ models: [{ name: "qwen3:8b" }] }));
		},
		async (url) => {
			process.env.OLLAMA_HOST = url;
			process.env.OLLAMA_DISCOVERY_TIMEOUT_MS = "500";
			try {
				const { pi, providers, commands } = makeFakePi();
				await ollamaModelsExtension(pi);
				assert.equal(providers.length, 1);
				assert.equal(providers[0].name, "ollama");
				assert.deepEqual(providers[0].config.models.map((m) => m.id), ["qwen3:8b"]);
				assert.equal(providers[0].config.models[0].reasoning, true);
				assert.equal(commands.has("ollama-refresh"), true);
			} finally {
				if (origHost === undefined) delete process.env.OLLAMA_HOST;
				else process.env.OLLAMA_HOST = origHost;
				if (origTimeout === undefined) delete process.env.OLLAMA_DISCOVERY_TIMEOUT_MS;
				else process.env.OLLAMA_DISCOVERY_TIMEOUT_MS = origTimeout;
			}
		},
	);
});

test("parseNumCtx parses num_ctx from Ollama /api/show parameters", () => {
	assert.equal(parseNumCtx(undefined), undefined);
	assert.equal(parseNumCtx(""), undefined);
	assert.equal(parseNumCtx("temperature 1\ntop_k 64"), undefined);
	assert.equal(
		parseNumCtx("num_ctx                        4096\nnum_thread                     4\ntemperature                    1"),
		4096,
	);
	assert.equal(parseNumCtx("num_ctx 8192\r\nnum_ctx 32768\r\n"), 32768);
	assert.equal(parseNumCtx("num_ctx 0\nnum_ctx -1024\nnum_ctx abc"), undefined);
});

test("resolveContextWindow clamps num_ctx against nativeContextLength", () => {
	// Both present: min(native, num_ctx)
	assert.equal(
		resolveContextWindow(
			{ name: "gemma4:12b-tuned" },
			{ parameters: "num_ctx 16384", model_info: { "gemma4.context_length": 262144 } },
		),
		16384,
	);
	// num_ctx larger than native: clamped to native
	assert.equal(
		resolveContextWindow(
			{ name: "gemma4:e4b-tuned", details: { context_length: 131072 } },
			{ parameters: "num_ctx 524288" },
		),
		131072,
	);
	// num_ctx alone when native is absent
	assert.equal(
		resolveContextWindow({ name: "custom:latest" }, { parameters: "num_ctx 12288" }),
		12288,
	);
	// native alone from model_info when num_ctx is absent
	assert.equal(
		extractNativeContextLength(
			{ name: "gemma4:12b" },
			{ model_info: { "gemma4.context_length": 262144 } },
		),
		262144,
	);
	assert.equal(
		resolveContextWindow({ name: "gemma4:12b" }, { model_info: { "gemma4.context_length": 262144 } }),
		262144,
	);
	// Neither present: fallback to DEFAULT_CONTEXT_WINDOW
	assert.equal(resolveContextWindow({ name: "custom:latest" }, null), DEFAULT_CONTEXT_WINDOW);
});

test("supportsTools and resolveIncludeNoTools filter models explicitly omitting tools", () => {
	assert.equal(resolveIncludeNoTools(undefined, undefined), false);
	assert.equal(resolveIncludeNoTools(undefined, "0"), false);
	assert.equal(resolveIncludeNoTools(undefined, "1"), true);
	assert.equal(resolveIncludeNoTools(true, "0"), true);
	assert.equal(resolveIncludeNoTools(false, "1"), false);

	assert.equal(supportsTools({ name: "legacy:latest" }, null), true);
	assert.equal(supportsTools({ name: "gemma4:12b" }, { capabilities: ["completion", "tools", "thinking"] }), true);
	assert.equal(supportsTools({ name: "gemma3:12b" }, { capabilities: ["completion", "vision"] }), false);
	assert.equal(supportsTools({ name: "gemma3:12b", capabilities: ["completion", "vision"] }, null), false);
});

test("discoverOllamaModels enriches via parallel /api/show with capabilities, num_ctx, and fallback", async () => {
	const showRequests = [];
	const showPayloads = {
		"gemma4:12b-tuned": {
			parameters: "num_ctx                        16384\nnum_batch                      256",
			capabilities: ["completion", "vision", "tools", "thinking"],
			model_info: { "gemma4.context_length": 262144 },
		},
		"gemma4:no-think": {
			parameters: "num_ctx 8192",
			capabilities: ["completion", "tools"],
			model_info: { "gemma4.context_length": 131072 },
		},
		"gemma3:12b-tuned": {
			parameters: "num_ctx 4096",
			capabilities: ["completion", "vision"],
			model_info: { "gemma3.context_length": 131072 },
		},
		"show-fails:latest": {
			status: 500,
		},
		"show-slow:latest": {
			hang: true,
		},
	};

	await withMockServer(
		async (req, res) => {
			if (req.url === "/api/tags" && req.method === "GET") {
				res.writeHead(200, { "Content-Type": "application/json" });
				res.end(JSON.stringify({
					models: [
						{ name: "gemma4:12b-tuned" },
						{ name: "gemma4:no-think" },
						{ name: "gemma3:12b-tuned" },
						{ name: "show-fails:latest", details: { context_length: 65536 } },
						{ name: "show-slow:latest", details: { context_length: 49152 } },
					],
				}));
				return;
			}
			if (req.url === "/api/show" && req.method === "POST") {
				let body = "";
				for await (const chunk of req) body += chunk;
				const { model } = JSON.parse(body);
				showRequests.push(model);
				const cfg = showPayloads[model];
				if (!cfg || cfg.status === 500) {
					res.writeHead(500);
					res.end("error");
					return;
				}
				if (cfg.hang) {
					// Intentionally never respond to verify showTimeoutMs fallback
					return;
				}
				res.writeHead(200, { "Content-Type": "application/json" });
				res.end(JSON.stringify(cfg));
				return;
			}
			res.writeHead(404);
			res.end();
		},
		async (url) => {
			const started = Date.now();
			const res = await discoverOllamaModels({ host: url, timeoutMs: 1000, showTimeoutMs: 100 });
			const elapsed = Date.now() - started;

			assert.equal(res.ok, true);
			assert.ok(elapsed < 1000, `expected bounded parallel /api/show timeout, took ${elapsed}ms`);
			assert.equal(showRequests.length, 5);

			const byId = new Map(res.models.map((m) => [m.id, m]));
			// gemma3:12b-tuned excluded by default (no "tools" capability)
			assert.equal(byId.has("gemma3:12b-tuned"), false);

			assert.equal(byId.get("gemma4:12b-tuned").contextWindow, 16384);
			assert.equal(byId.get("gemma4:12b-tuned").reasoning, true);
			assert.deepEqual(byId.get("gemma4:12b-tuned").input, ["text", "image"]);

			// /api/show capabilities explicitly omit "thinking" and "vision"
			assert.equal(byId.get("gemma4:no-think").contextWindow, 8192);
			assert.equal(byId.get("gemma4:no-think").reasoning, false);
			assert.deepEqual(byId.get("gemma4:no-think").input, ["text"]);

			// /api/show failures and timeouts fall back to /api/tags metadata
			assert.equal(byId.get("show-fails:latest").contextWindow, 65536);
			assert.equal(byId.get("show-slow:latest").contextWindow, 49152);

			// OLLAMA_INCLUDE_NO_TOOLS=1 includes gemma3:12b-tuned with its clamped num_ctx
			const allRes = await discoverOllamaModels({
				host: url,
				timeoutMs: 1000,
				showTimeoutMs: 100,
				env: { OLLAMA_INCLUDE_NO_TOOLS: "1" },
			});
			const allById = new Map(allRes.models.map((m) => [m.id, m]));
			assert.equal(allById.has("gemma3:12b-tuned"), true);
			assert.equal(allById.get("gemma3:12b-tuned").contextWindow, 4096);
			assert.equal(allById.get("gemma3:12b-tuned").reasoning, false);
			assert.deepEqual(allById.get("gemma3:12b-tuned").input, ["text", "image"]);
		},
	);
});
