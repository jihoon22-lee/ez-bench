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
  RunQuery,
  RunRecord,
  TargetSpec,
  TargetsResponse,
  TrialRecord,
  TrialTrace,
  UsageResponse,
} from "./types";

export async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch("/api" + url, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!res.ok) {
    const detail = (await res.json().catch(() => ({}))).detail;
    const message = Array.isArray(detail)
      ? detail.map((d) => d.field + " · " + d.message).join("\n")
      : detail;
    throw new Error(message || "요청에 실패했습니다 (HTTP " + res.status + ")");
  }
  return res.json();
}
const post = <T>(url: string, data?: unknown) =>
  request<T>(url, { method: "POST", body: JSON.stringify(data) });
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
  health: () => request<HealthInfo>("/health"),
  latest: (filters: object) =>
    request<{ api_version: 1; results: LatestResult[] }>(
      "/v1/results/latest?" + qs(filters),
    ),
  targets: (probe = false, independent = false) =>
    request<TargetsResponse>(
      "/targets?" + qs({ probe_models: probe, independent }),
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
    ),
  preflight: (payload: object) =>
    post<Preflight>("/benchmarks/preflight", payload),
  bundle: (action: "export" | "import", payload: object) =>
    post<{
      sha256?: string;
      loaded_images?: string[];
      manifest: { files: Record<string, string> };
    }>("/bundles/" + action, payload),
  runs: (query: RunQuery = {}) =>
    request<{ runs: RunRecord[]; total: number }>("/runs?" + qs(query)),
  run: (id: string) => request<{ run: RunRecord }>(runPath(id)),
  preview: (data: object, signal?: AbortSignal) =>
    request<RunPreview>("/runs/preview", {
      method: "POST",
      body: JSON.stringify(data),
      signal,
    }),
  create: (data: object) => post<{ run: RunRecord }>("/runs", data),
  remove: (id: string) => request(runPath(id), { method: "DELETE" }),
  rename: (id: string, name: string) =>
    request(runPath(id), { method: "PATCH", body: JSON.stringify({ name }) }),
  control: (id: string, action: string) =>
    post<{ run?: RunRecord; reset_count?: number }>(runPath(id) + "/" + action),
  trials: (id: string) =>
    request<{ trials: TrialRecord[] }>(runPath(id) + "/trials?compact=true"),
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
