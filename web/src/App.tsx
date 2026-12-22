import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { RunDetail } from "./components/RunDetail";
import { RunLauncher } from "./components/RunLauncher";
import { TargetsCatalogView } from "./components/TargetsCatalogView";
import type { BenchmarkSpec, HealthInfo, PresetSpec, RunRecord, TargetsResponse } from "./types";

type ActiveView = { kind: "launcher" } | { kind: "catalog" } | { kind: "run"; runId: string };

export function App() {
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [targetsInfo, setTargetsInfo] = useState<TargetsResponse | null>(null);
  const [benchmarks, setBenchmarks] = useState<BenchmarkSpec[]>([]);
  const [presets, setPresets] = useState<PresetSpec[]>([]);
  const [runs, setRuns] = useState<RunRecord[]>([]);
  const [view, setView] = useState<ActiveView>({ kind: "launcher" });

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const refreshAll = useCallback(async () => {
    const [h, t, b, p, r] = await Promise.all([
      api.health(),
      api.targets(false),
      api.benchmarks(),
      api.presets(),
      api.runs(),
    ]);
    setHealth(h);
    setTargetsInfo(t);
    setBenchmarks(b.benchmarks);
    setPresets(p.presets);
    setRuns(r.runs);
  }, []);

  const refreshRunsOnly = useCallback(async () => {
    const r = await api.runs();
    setRuns(r.runs);
  }, []);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span>ez-bench</span>
          <span className="brand-pill">Model × Harness Cockpit · v{health?.version || "0.1.0"}</span>
        </div>
        <div className="status-pills">
          <span className={`pill ${health?.docker_available ? "good" : "bad"}`}>
            Docker {health?.docker_available ? "OK" : "Missing"}
          </span>
          <span className={`pill ${targetsInfo?.ez_code_daemon.connected ? "good" : ""}`}>
            ez-code {targetsInfo?.ez_code_daemon.connected ? "Live" : targetsInfo?.ez_code_instance_root ? "Static" : "Standalone"}
          </span>
          {health?.corporate_network.ca_bundle_detected && <span className="pill info">CA Bundle Ready</span>}
          <button
            className="btn sm"
            onClick={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
          >
            {theme === "dark" ? "라이트" : "다크"}
          </button>
        </div>
      </header>

      <div className="workspace">
        <aside className="sidebar">
          <div className="nav-row">
            <button
              className={`btn sm ${view.kind === "launcher" ? "primary" : ""}`}
              onClick={() => setView({ kind: "launcher" })}
            >
              + 새 실행
            </button>
            <button
              className={`btn sm ${view.kind === "catalog" ? "primary" : ""}`}
              onClick={() => setView({ kind: "catalog" })}
            >
              타깃 · 벤치
            </button>
          </div>

          <div>
            <div className="section-label">실행 기록 ({runs.length})</div>
            {runs.length === 0 ? (
              <div className="sub" style={{ padding: "8px 4px" }}>
                아직 실행 기록이 없습니다.
              </div>
            ) : (
              runs.map((r) => {
                const active = view.kind === "run" && view.runId === r.id;
                return (
                  <button
                    key={r.id}
                    className={`run-item ${active ? "active" : ""}`}
                    onClick={() => setView({ kind: "run", runId: r.id })}
                  >
                    <div className="run-item-title">{r.name}</div>
                    <div className="run-item-meta">
                      <span>{r.status}</span>
                      <span>
                        {r.passed_trials}/{r.total_trials}
                        {r.infra_error_trials > 0 ? ` · infra:${r.infra_error_trials}` : ""}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </aside>

        <main className="main">
          {view.kind === "launcher" && (
            <RunLauncher
              targets={targetsInfo?.targets || []}
              benchmarks={benchmarks}
              presets={presets}
              onLaunched={(run) => {
                void refreshRunsOnly();
                setView({ kind: "run", runId: run.id });
              }}
            />
          )}
          {view.kind === "catalog" && (
            <TargetsCatalogView
              targetsInfo={targetsInfo}
              benchmarks={benchmarks}
              onRefresh={refreshAll}
            />
          )}
          {view.kind === "run" && (
            <RunDetail runId={view.runId} onRunMutated={() => void refreshRunsOnly()} />
          )}
        </main>
      </div>
    </div>
  );
}
