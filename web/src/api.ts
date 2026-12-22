import type {
  BenchmarkSpec,
  ComparisonMatrix,
  HealthInfo,
  PresetSpec,
  RunRecord,
  TargetSpec,
  TargetsResponse,
  TaskCompareResponse,
  TrialRecord,
} from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const body = await res.text();
    let msg = body;
    try {
      const parsed = JSON.parse(body);
      if (parsed?.detail) msg = String(parsed.detail);
    } catch {
      // keep raw body
    }
    throw new Error(msg || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => req<HealthInfo>("/api/health"),
  targets: (probeModels = false) =>
    req<TargetsResponse>(`/api/targets?probe_models=${probeModels ? "true" : "false"}`),
  saveTarget: (target: Partial<TargetSpec>) =>
    req<{ ok: boolean; target: TargetSpec }>("/api/targets", {
      method: "POST",
      body: JSON.stringify(target),
    }),
  deleteTarget: (id: string) =>
    req<{ ok: boolean }>(`/api/targets/${encodeURIComponent(id)}`, { method: "DELETE" }),
  benchmarks: () => req<{ benchmarks: BenchmarkSpec[] }>("/api/benchmarks"),
  presets: () => req<{ presets: PresetSpec[] }>("/api/presets"),
  prefetchBenchmark: (id: string, pullImages = false) =>
    req<Record<string, unknown>>(
      `/api/benchmarks/${encodeURIComponent(id)}/prefetch?pull_images=${pullImages ? "true" : "false"}`,
      { method: "POST" },
    ),
  runs: () => req<{ runs: RunRecord[] }>("/api/runs"),
  createRun: (payload: Record<string, unknown>) =>
    req<{ run: RunRecord }>("/api/runs", { method: "POST", body: JSON.stringify(payload) }),
  run: (id: string) => req<{ run: RunRecord }>(`/api/runs/${encodeURIComponent(id)}`),
  deleteRun: (id: string) => req<{ ok: boolean }>(`/api/runs/${encodeURIComponent(id)}`, { method: "DELETE" }),
  pauseRun: (id: string) => req<{ run: RunRecord }>(`/api/runs/${encodeURIComponent(id)}/pause`, { method: "POST" }),
  resumeRun: (id: string) =>
    req<{ run: RunRecord }>(`/api/runs/${encodeURIComponent(id)}/resume`, { method: "POST" }),
  cancelRun: (id: string) =>
    req<{ run: RunRecord }>(`/api/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  retryRun: (id: string, infraOnly = true) =>
    req<{ run_id: string; reset_count: number }>(
      `/api/runs/${encodeURIComponent(id)}/retry?infra_only=${infraOnly ? "true" : "false"}`,
      { method: "POST" },
    ),
  trials: (runId: string) => req<{ trials: TrialRecord[] }>(`/api/runs/${encodeURIComponent(runId)}/trials`),
  trialTrace: (runId: string, trialId: string) =>
    req<{ trial: TrialRecord; events: Record<string, unknown>[] }>(
      `/api/runs/${encodeURIComponent(runId)}/trials/${encodeURIComponent(trialId)}/trace`,
    ),
  compareTask: (runId: string, benchmarkId: string, taskId: string) =>
    req<TaskCompareResponse>(
      `/api/runs/${encodeURIComponent(runId)}/compare-task?benchmark_id=${encodeURIComponent(benchmarkId)}&task_id=${encodeURIComponent(taskId)}`,
    ),
  exportBundle: (outputPath: string, benchmarks: string[], dockerImages: string[] = []) =>
    req<Record<string, unknown>>("/api/bundles/export", {
      method: "POST",
      body: JSON.stringify({ output_path: outputPath, benchmarks, docker_images: dockerImages }),
    }),
  importBundle: (bundlePath: string) =>
    req<Record<string, unknown>>("/api/bundles/import", {
      method: "POST",
      body: JSON.stringify({ bundle_path: bundlePath }),
    }),
  matrix: (runId: string) => req<ComparisonMatrix>(`/api/runs/${encodeURIComponent(runId)}/matrix`),
};
