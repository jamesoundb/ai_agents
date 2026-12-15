import type { ExtensionAPI, ProviderConfig, ProviderModelConfig } from "@earendil-works/pi-coding-agent";

export const DEFAULT_OLLAMA_HOST = "http://localhost:11434";
export const DEFAULT_DISCOVERY_TIMEOUT_MS = 500;
export const DEFAULT_CONTEXT_WINDOW = 32_768;
export const DEFAULT_MAX_TOKENS = 8_192;

const REASONING_FAMILY_PATTERN = /(?:^|[-_.:/])(gemma4|qwen3|deepseek-r1|qwq|o1|o3)(?:$|[-_.:/])/;

export interface OllamaTagDetails {
	parent_model?: string;
	format?: string;
	family?: string;
	families?: string[];
	parameter_size?: string;
	quantization_level?: string;
	context_length?: number;
}

export interface OllamaTagModel {
	name?: string;
	model?: string;
	size?: number;
	details?: OllamaTagDetails;
	capabilities?: string[];
}

export interface OllamaTagsResponse {
	models?: OllamaTagModel[];
}

export interface DiscoverOllamaOptions {
	host?: string;
	timeoutMs?: number;
	env?: NodeJS.ProcessEnv;
	fetchImpl?: typeof fetch;
	signal?: AbortSignal;
}

export interface DiscoverOllamaResult {
	ok: boolean;
	host: string;
	models: ProviderModelConfig[];
	error?: string;
}

export function normalizeOllamaHost(raw?: string): string {
	const trimmed = raw?.trim();
	if (!trimmed) return DEFAULT_OLLAMA_HOST;
	const withScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(trimmed) ? trimmed : `http://${trimmed}`;
	return withScheme.replace(/\/+$/, "");
}

export function resolveDiscoveryTimeoutMs(
	explicit?: number,
	envValue?: string,
): number {
	if (typeof explicit === "number" && Number.isFinite(explicit) && explicit > 0) {
		return Math.floor(explicit);
	}
	if (envValue !== undefined && envValue.trim() !== "") {
		const parsed = Number(envValue.trim());
		if (Number.isFinite(parsed) && parsed > 0) {
			return Math.floor(parsed);
		}
	}
	return DEFAULT_DISCOVERY_TIMEOUT_MS;
}

export function inferReasoning(tag: OllamaTagModel): boolean {
	if (Array.isArray(tag.capabilities)) {
		for (const cap of tag.capabilities) {
			const lower = String(cap).toLowerCase();
			if (lower === "thinking" || lower === "reasoning") {
				return true;
			}
		}
	}

	const candidates: string[] = [];
	if (tag.name) candidates.push(tag.name);
	if (tag.model && tag.model !== tag.name) candidates.push(tag.model);
	if (tag.details?.family) candidates.push(tag.details.family);
	if (Array.isArray(tag.details?.families)) {
		candidates.push(...tag.details.families);
	}

	for (const raw of candidates) {
		const lower = String(raw).trim().toLowerCase();
		if (REASONING_FAMILY_PATTERN.test(lower)) {
			return true;
		}
	}
	return false;
}

export function inferInputModalities(tag: OllamaTagModel): ("text" | "image")[] {
	const hasVisionCap = Array.isArray(tag.capabilities)
		&& tag.capabilities.some((cap) => String(cap).toLowerCase() === "vision");
	const hasVisionFamily = Array.isArray(tag.details?.families)
		&& tag.details.families.some((fam) => {
			const lower = String(fam).toLowerCase();
			return lower === "clip" || lower === "mllama" || lower.includes("vision");
		});
	return hasVisionCap || hasVisionFamily ? ["text", "image"] : ["text"];
}

export function toProviderModelConfig(tag: OllamaTagModel, host: string): ProviderModelConfig | null {
	const id = (tag.name ?? tag.model ?? "").trim();
	if (!id) return null;

	const rawContext = tag.details?.context_length;
	const contextWindow = typeof rawContext === "number" && Number.isFinite(rawContext) && rawContext > 0
		? Math.floor(rawContext)
		: DEFAULT_CONTEXT_WINDOW;
	const maxTokens = Math.min(contextWindow, Math.max(DEFAULT_MAX_TOKENS, Math.min(16_384, Math.floor(contextWindow / 4))));

	return {
		id,
		name: id,
		api: "openai-completions",
		baseUrl: `${host}/v1`,
		reasoning: inferReasoning(tag),
		input: inferInputModalities(tag),
		cost: {
			input: 0,
			output: 0,
			cacheRead: 0,
			cacheWrite: 0,
		},
		contextWindow,
		maxTokens,
	};
}

export async function discoverOllamaModels(
	options: DiscoverOllamaOptions = {},
): Promise<DiscoverOllamaResult> {
	const env = options.env ?? process.env;
	const host = normalizeOllamaHost(options.host ?? env.OLLAMA_HOST);
	const timeoutMs = resolveDiscoveryTimeoutMs(options.timeoutMs, env.OLLAMA_DISCOVERY_TIMEOUT_MS);
	const fetchFn = options.fetchImpl ?? globalThis.fetch;

	const timeoutSignal = AbortSignal.timeout(timeoutMs);
	const signal = options.signal ? AbortSignal.any([options.signal, timeoutSignal]) : timeoutSignal;

	try {
		const response = await fetchFn(`${host}/api/tags`, {
			method: "GET",
			headers: { Accept: "application/json" },
			signal,
		});
		if (!response.ok) {
			return {
				ok: false,
				host,
				models: [],
				error: `HTTP ${response.status} ${response.statusText}`.trim(),
			};
		}
		const payload = (await response.json()) as OllamaTagsResponse | null;
		const rawModels = Array.isArray(payload?.models) ? payload.models : [];
		const seen = new Set<string>();
		const models: ProviderModelConfig[] = [];
		for (const entry of rawModels) {
			const model = toProviderModelConfig(entry, host);
			if (!model || seen.has(model.id)) continue;
			seen.add(model.id);
			models.push(model);
		}
		return { ok: true, host, models };
	} catch (error) {
		const message = error instanceof Error ? error.message : String(error);
		return { ok: false, host, models: [], error: message };
	}
}

export function buildOllamaProviderConfig(
	host: string,
	models: ProviderModelConfig[],
	options: Omit<DiscoverOllamaOptions, "host"> = {},
): ProviderConfig {
	return {
		name: "Ollama",
		baseUrl: `${host}/v1`,
		api: "openai-completions",
		apiKey: "ollama",
		models,
		refreshModels: async (context) => {
			if (!context.allowNetwork) {
				return models;
			}
			const result = await discoverOllamaModels({
				...options,
				host,
				signal: context.signal,
			});
			return result.ok ? result.models : models;
		},
	};
}

export function createOllamaModelsExtension(
	options: DiscoverOllamaOptions = {},
): (pi: ExtensionAPI) => Promise<void> {
	return async function ollamaModelsExtension(pi: ExtensionAPI): Promise<void> {
		let lastModels: ProviderModelConfig[] = [];

		const registerFromDiscovery = async (overrideSignal?: AbortSignal): Promise<DiscoverOllamaResult> => {
			const result = await discoverOllamaModels({
				...options,
				signal: overrideSignal ?? options.signal,
			});
			if (result.ok) {
				lastModels = result.models;
				pi.registerProvider(
					"ollama",
					buildOllamaProviderConfig(result.host, result.models, options),
				);
			} else if (lastModels.length === 0) {
				// Register empty provider with refreshModels hook so Pi startup never blocks or throws.
				pi.registerProvider(
					"ollama",
					buildOllamaProviderConfig(result.host, [], options),
				);
			}
			return result;
		};

		await registerFromDiscovery();

		pi.registerCommand("ollama-refresh", {
			description: "Refresh locally installed Ollama models from /api/tags",
			handler: async (_args, ctx) => {
				const result = await registerFromDiscovery();
				if (result.ok) {
					const summary = result.models.length > 0
						? `Ollama: refreshed ${result.models.length} model(s) from ${result.host} (${result.models.map((m) => m.id).join(", ")})`
						: `Ollama: no models installed at ${result.host}`;
					ctx?.ui?.notify?.(summary, "info");
				} else {
					ctx?.ui?.notify?.(
						`Ollama: could not reach ${result.host} (${result.error ?? "unknown error"})`,
						"warning",
					);
				}
			},
		});
	};
}

export default async function ollamaModelsExtension(pi: ExtensionAPI): Promise<void> {
	await createOllamaModelsExtension()(pi);
}
