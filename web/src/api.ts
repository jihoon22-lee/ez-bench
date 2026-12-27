import type {
  BenchmarkSpec,
  LatestResult,
  Mapping,
  ComparisonMatrix,
  CrossRun,
  HealthInfo,
  Preflight,
  PresetSpec,
  RunEventItem,
  RunPreview,
  RunRecipe,
  RunQuery,
  RunRecord,
  TargetSpec,
  TargetsResponse,
  TrialRecord,
  TrialTrace,
  UsageResponse,
} from "./types";

export const DEFAULT_TIMEOUT_MS = 20_000;
export const LONG_TIMEOUT_MS = 600_000;

export async function request<T>(
  url: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  const {
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal: outerSignal,
    ...rest
  } = init ?? {};
  const controller = new AbortController();
  let timedOut = false;
  const onAbort = () => controller.abort(outerSignal?.reason);
  if (outerSignal) {
    if (outerSignal.aborted) controller.abort(outerSignal.reason);
    else outerSignal.addEventListener("abort", onAbort, { once: true });
  }
  const timer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;
  try {
    const res = await fetch("/api" + url, {
      ...rest,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...rest.headers },
    });
    if (!res.ok) {
      const detail = (await res.json().catch(() => ({}))).detail;
      const message = Array.isArray(detail)
        ? detail.map((d) => d.field + " · " + d.message).join("\n")
        : detail;
      throw new Error(
        message || "요청에 실패했습니다 (HTTP " + res.status + ")",
      );
    }
    return res.json();
  } catch (err) {
    if (timedOut) {
      throw new Error("요청 시간이 초과되었습니다. 서버 상태를 확인하세요.");
    }
    throw err;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    outerSignal?.removeEventListener("abort", onAbort);
  }
}

const post = <T>(url: string, data?: unknown, timeoutMs = DEFAULT_TIMEOUT_MS) =>
  request<T>(url, {
    method: "POST",
    body: JSON.stringify(data),
    timeoutMs,
  });

export function qs(data: object) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(data)) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item !== null && item !== undefined && item !== "")
        params.append(key, String(item));
    }
  }
  return params.toString();
}
export const runPath = (id: string) => "/runs/" + encodeURIComponent(id);
export const api = {
  templates: () => request<{ names: string[] }>("/templates"),
  recipe: (id: string) => request<RunRecipe>(runPath(id) + "/recipe"),
  template: (name: string) =>
    request<RunRecipe>("/templates/" + encodeURIComponent(name)),
  saveTemplate: (name: string, value: object) =>
    request("/templates/" + encodeURIComponent(name), {
      method: "PUT",
      body: JSON.stringify(value),
    }),
  deleteTemplate: (name: string) =>
    request("/templates/" + encodeURIComponent(name), { method: "DELETE" }),
  health: () => request<HealthInfo>("/health", { timeoutMs: 10_000 }),
  latest: (filters: object) =>
    request<{ api_version: 1; results: LatestResult[] }>(
      "/v1/results/latest?" + qs(filters),
    ),
  targets: (probe = false, independent = false) =>
    request<TargetsResponse>(
      "/targets?" + qs({ probe_models: probe, independent }),
      { timeoutMs: probe ? 60_000 : DEFAULT_TIMEOUT_MS },
    ),
  mappings: () => request<{ mappings: Mapping[] }>("/ez-code/mappings"),
  addMapping: (item: Mapping) =>
    post<{ mappings: Mapping[] }>("/ez-code/mappings", item),
  removeMapping: (provider_id: string) =>
    request<{ mappings: Mapping[] }>(
      "/ez-code/mappings?" + qs({ provider_id }),
      { method: "DELETE" },
    ),
  usage: (params: object) =>
    request<UsageResponse>("/ez-code/usage?" + qs(params)),
  saveTarget: (target: Partial<TargetSpec>) =>
    post<{ target: TargetSpec }>("/targets", target),
  deleteTarget: (id: string) =>
    request("/targets/" + encodeURIComponent(id), { method: "DELETE" }),
  benchmarks: () => request<{ benchmarks: BenchmarkSpec[] }>("/benchmarks"),
  presets: () => request<{ presets: PresetSpec[] }>("/presets"),
  tasks: (bid: string) =>
    request<{ tasks: string[] }>(
      "/benchmarks/" + encodeURIComponent(bid) + "/tasks",
    ),
  prefetch: (id: string, pull: boolean) =>
    post<{
      returncode: number;
      stderr_tail: string;
      cached_tasks: number;
      built_images: number;
    }>(
      "/benchmarks/" + encodeURIComponent(id) + "/prefetch?pull_images=" + pull,
      undefined,
      LONG_TIMEOUT_MS,
    ),
  preflight: (payload: object) =>
    post<Preflight>("/benchmarks/preflight", payload, LONG_TIMEOUT_MS),
  bundle: (action: "export" | "import", payload: object) =>
    post<{
      sha256?: string;
      loaded_images?: string[];
      manifest: { files: Record<string, string> };
    }>("/bundles/" + action, payload, LONG_TIMEOUT_MS),
  runs: (query: RunQuery = {}) =>
    request<{ runs: RunRecord[]; total: number }>("/runs?" + qs(query)),
  run: (id: string) => request<{ run: RunRecord }>(runPath(id)),
  preview: (data: object, signal?: AbortSignal) =>
    request<RunPreview>("/runs/preview", {
      method: "POST",
      body: JSON.stringify(data),
      signal,
      timeoutMs: 30_000,
    }),
  create: (data: object) => post<{ run: RunRecord }>("/runs", data, 30_000),
  remove: (id: string) => request(runPath(id), { method: "DELETE" }),
  progress: (id: string) =>
    request<{
      total_tokens: number | null;
      usage_trials: number;
      finished: number;
      retries: number;
      inflight: Record<
        string,
        { http_requests: number; total_tokens: number; usage_samples: number }
      >;
    }>(runPath(id) + "/progress"),
  rename: (id: string, name: string, fields: object = {}) =>
    request(runPath(id), {
      method: "PATCH",
      body: JSON.stringify({ name, ...fields }),
    }),
  control: (id: string, action: string) =>
    post<{ run?: RunRecord; run_id?: string; reset_count?: number }>(
      runPath(id) + "/" + action,
      undefined,
      action === "reanalyze" ? 120_000 : DEFAULT_TIMEOUT_MS,
    ),
  trials: (id: string, options: object = {}) =>
    request<{ trials: TrialRecord[]; total: number; categories: string[] }>(
      runPath(id) + "/trials?" + qs({ compact: true, limit: 100, ...options }),
    ),
  compareTask: (id: string, benchmark_id: string, task_id: string) =>
    request<{
      run_id: string;
      benchmark_id: string;
      task_id: string;
      entries: { trial: TrialRecord; events: Record<string, unknown>[] }[];
    }>(runPath(id) + "/compare-task?" + qs({ benchmark_id, task_id })),
  trace: (id: string, trialId: string, offset = 0, attempt?: number) =>
    request<TrialTrace>(
      runPath(id) +
        "/trials/" +
        encodeURIComponent(trialId) +
        "/trace?" +
        qs({ attempt, offset, limit: 200 }),
    ),
  history: (id: string) =>
    request<{ events: RunEventItem[] }>(runPath(id) + "/history"),
  matrix: (id: string, scope?: string) =>
    request<ComparisonMatrix>(
      runPath(id) + "/matrix?" + qs({ charts: !!scope, benchmark_id: scope }),
    ),
  compare: (params: object) =>
    request<CrossRun>("/compare-runs?" + qs({ ...params, charts: true })),
};
