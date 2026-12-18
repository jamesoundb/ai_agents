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

export interface OllamaShowResponse {
	parameters?: string;
	capabilities?: string[];
	details?: OllamaTagDetails;
	model_info?: Record<string, unknown>;
}

export interface DiscoverOllamaOptions {
	host?: string;
	timeoutMs?: number;
	showTimeoutMs?: number;
	includeNoTools?: boolean;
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

export function resolveIncludeNoTools(explicit?: boolean, envValue?: string): boolean {
	if (typeof explicit === "boolean") return explicit;
	return envValue?.trim() === "1";
}

export function parseNumCtx(parameters?: string): number | undefined {
	if (typeof parameters !== "string" || parameters.trim() === "") return undefined;
	let result: number | undefined;
	for (const line of parameters.split(/\r?\n/)) {
		const match = /^\s*num_ctx\s+(\d+)\s*$/.exec(line);
		if (!match) continue;
		const parsed = Number(match[1]);
		if (Number.isFinite(parsed) && parsed > 0) {
			result = Math.floor(parsed);
		}
	}
	return result;
}

function toPositiveInt(value: unknown): number | undefined {
	if (typeof value === "number" && Number.isFinite(value) && value > 0) {
		return Math.floor(value);
	}
	return undefined;
}

export function extractNativeContextLength(
	tag: OllamaTagModel,
	show?: OllamaShowResponse | null,
): number | undefined {
	const fromShowDetails = toPositiveInt(show?.details?.context_length);
	if (fromShowDetails !== undefined) return fromShowDetails;

	if (show?.model_info && typeof show.model_info === "object") {
		const direct = toPositiveInt(show.model_info.context_length);
		if (direct !== undefined) return direct;
		for (const [key, value] of Object.entries(show.model_info)) {
			if (key.endsWith(".context_length")) {
				const parsed = toPositiveInt(value);
				if (parsed !== undefined) return parsed;
			}
		}
	}

	return toPositiveInt(tag.details?.context_length);
}

export function resolveContextWindow(
	tag: OllamaTagModel,
	show?: OllamaShowResponse | null,
): number {
	const nativeCtx = extractNativeContextLength(tag, show);
	const numCtx = parseNumCtx(show?.parameters);
	if (nativeCtx !== undefined && numCtx !== undefined) {
		return Math.min(nativeCtx, numCtx);
	}
	if (numCtx !== undefined) return numCtx;
	if (nativeCtx !== undefined) return nativeCtx;
	return DEFAULT_CONTEXT_WINDOW;
}

function normalizeCapabilities(raw?: string[]): string[] | undefined {
	if (!Array.isArray(raw)) return undefined;
	return raw.map((cap) => String(cap).trim().toLowerCase());
}

export function supportsTools(
	tag: OllamaTagModel,
	show?: OllamaShowResponse | null,
): boolean {
	const caps = normalizeCapabilities(show?.capabilities) ?? normalizeCapabilities(tag.capabilities);
	if (caps === undefined) return true;
	return caps.includes("tools");
}

export function inferReasoning(
	tag: OllamaTagModel,
	show?: OllamaShowResponse | null,
): boolean {
	const showCaps = normalizeCapabilities(show?.capabilities);
	if (showCaps !== undefined) {
		return showCaps.includes("thinking") || showCaps.includes("reasoning");
	}

	const tagCaps = normalizeCapabilities(tag.capabilities);
	if (tagCaps !== undefined && (tagCaps.includes("thinking") || tagCaps.includes("reasoning"))) {
		return true;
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

export function inferInputModalities(
	tag: OllamaTagModel,
	show?: OllamaShowResponse | null,
): ("text" | "image")[] {
	const showCaps = normalizeCapabilities(show?.capabilities);
	if (showCaps !== undefined) {
		return showCaps.includes("vision") ? ["text", "image"] : ["text"];
	}

	const tagCaps = normalizeCapabilities(tag.capabilities);
	const hasVisionCap = tagCaps !== undefined && tagCaps.includes("vision");
	const hasVisionFamily = Array.isArray(tag.details?.families)
		&& tag.details.families.some((fam) => {
			const lower = String(fam).toLowerCase();
			return lower === "clip" || lower === "mllama" || lower.includes("vision");
		});
	return hasVisionCap || hasVisionFamily ? ["text", "image"] : ["text"];
}

export function toProviderModelConfig(
	tag: OllamaTagModel,
	host: string,
	show?: OllamaShowResponse | null,
): ProviderModelConfig | null {
	const id = (tag.name ?? tag.model ?? "").trim();
	if (!id) return null;

	const contextWindow = resolveContextWindow(tag, show);
	const maxTokens = Math.min(contextWindow, Math.max(DEFAULT_MAX_TOKENS, Math.min(16_384, Math.floor(contextWindow / 4))));

	return {
		id,
		name: id,
		api: "openai-completions",
		baseUrl: `${host}/v1`,
		reasoning: inferReasoning(tag, show),
		input: inferInputModalities(tag, show),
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

async function fetchOllamaShow(
	host: string,
	model: string,
	timeoutMs: number,
	fetchFn: typeof fetch,
	parentSignal?: AbortSignal,
): Promise<OllamaShowResponse | null> {
	const timeoutSignal = AbortSignal.timeout(timeoutMs);
	const signal = parentSignal ? AbortSignal.any([parentSignal, timeoutSignal]) : timeoutSignal;
	try {
		const response = await fetchFn(`${host}/api/show`, {
			method: "POST",
			headers: {
				Accept: "application/json",
				"Content-Type": "application/json",
			},
			body: JSON.stringify({ model }),
			signal,
		});
		if (!response.ok) return null;
		const payload = (await response.json()) as OllamaShowResponse | null;
		return payload && typeof payload === "object" ? payload : null;
	} catch {
		return null;
	}
}

export async function discoverOllamaModels(
	options: DiscoverOllamaOptions = {},
): Promise<DiscoverOllamaResult> {
	const env = options.env ?? process.env;
	const host = normalizeOllamaHost(options.host ?? env.OLLAMA_HOST);
	const timeoutMs = resolveDiscoveryTimeoutMs(options.timeoutMs, env.OLLAMA_DISCOVERY_TIMEOUT_MS);
	const showTimeoutMs = typeof options.showTimeoutMs === "number" && Number.isFinite(options.showTimeoutMs) && options.showTimeoutMs > 0
		? Math.floor(options.showTimeoutMs)
		: timeoutMs;
	const includeNoTools = resolveIncludeNoTools(options.includeNoTools, env.OLLAMA_INCLUDE_NO_TOOLS);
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
		const uniqueEntries: Array<{ id: string; tag: OllamaTagModel }> = [];
		for (const entry of rawModels) {
			const id = (entry.name ?? entry.model ?? "").trim();
			if (!id || seen.has(id)) continue;
			seen.add(id);
			uniqueEntries.push({ id, tag: entry });
		}

		const showResults = await Promise.all(
			uniqueEntries.map(({ id }) => fetchOllamaShow(host, id, showTimeoutMs, fetchFn, options.signal)),
		);

		const models: ProviderModelConfig[] = [];
		for (let i = 0; i < uniqueEntries.length; i += 1) {
			const { tag } = uniqueEntries[i];
			const show = showResults[i];
			if (!includeNoTools && !supportsTools(tag, show)) continue;
			const model = toProviderModelConfig(tag, host, show);
			if (model) models.push(model);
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
