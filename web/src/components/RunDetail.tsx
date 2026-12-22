import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  ComparisonMatrix,
  RunEventItem,
  RunRecord,
  TaskCompareResponse,
  TrialRecord,
} from "../types";
import { SideBySideCompare } from "./SideBySideCompare";

interface Props {
  runId: string;
  onRunMutated: () => void;
}

export function RunDetail({ runId, onRunMutated }: Props) {
  const [run, setRun] = useState<RunRecord | null>(null);
  const [matrix, setMatrix] = useState<ComparisonMatrix | null>(null);
  const [events, setEvents] = useState<RunEventItem[]>([]);
  const [selectedTrialId, setSelectedTrialId] = useState<string | null>(null);
  const [traceDetail, setTraceDetail] = useState<{
    trial: TrialRecord;
    events: Record<string, unknown>[];
  } | null>(null);
  const [compareData, setCompareData] = useState<TaskCompareResponse | null>(null);
  const [benchFilter, setBenchFilter] = useState<string>("ALL");
  const [taskSearch, setTaskSearch] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadSnapshot = async () => {
    try {
      const [rRes, mRes] = await Promise.all([api.run(runId), api.matrix(runId)]);
      setRun(rRes.run);
      setMatrix(mRes);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  useEffect(() => {
    setSelectedTrialId(null);
    setTraceDetail(null);
    setCompareData(null);
    setBenchFilter("ALL");
    setTaskSearch("");
    setEvents([]);
    void loadSnapshot();

    const es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
    const onAnyEvent = (ev: MessageEvent) => {
      try {
        const parsed = JSON.parse(ev.data) as RunEventItem;
        setEvents((prev) => [...prev.slice(-149), parsed]);
        void loadSnapshot();
        onRunMutated();
      } catch {
        // ignore keepalive
      }
    };
    for (const kind of [
      "run_created",
      "run_started",
      "trial_started",
      "trial_finished",
      "trial_backoff",
      "run_paused",
      "run_resumed",
      "run_completed",
      "run_cancelled",
      "run_retry",
    ]) {
      es.addEventListener(kind, onAnyEvent);
    }
    return () => es.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  useEffect(() => {
    if (!selectedTrialId) return;
    let alive = true;
    api
      .trialTrace(runId, selectedTrialId)
      .then((res) => {
        if (alive) setTraceDetail(res);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [runId, selectedTrialId]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await loadSnapshot();
      onRunMutated();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!run || !matrix) {
    return <div className="card">실행 정보를 불러오는 중...</div>;
  }

  const pct = run.total_trials > 0 ? Math.round((run.completed_trials / run.total_trials) * 100) : 0;
  const targetIds = run.target_ids;
  const displayedCells =
    benchFilter === "ALL"
      ? matrix.overall_by_target
      : matrix.cells.filter((c) => c.benchmark_id === benchFilter);
  const filteredTasks = matrix.task_matrix.filter((row) => {
    if (benchFilter !== "ALL" && row.benchmark_id !== benchFilter) return false;
    if (taskSearch.trim()) {
      const q = taskSearch.trim().toLowerCase();
      return row.task_id.toLowerCase().includes(q) || row.benchmark_id.toLowerCase().includes(q);
    }
    return true;
  });

  const openSideBySide = async (benchmarkId: string, taskId: string) => {
    try {
      const res = await api.compareTask(run.id, benchmarkId, taskId);
      setCompareData(res);
      setTraceDetail(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title" style={{ marginBottom: 4 }}>
              {run.name}
            </h2>
            <div className="sub">
              {run.id} · preset={run.preset} · profile={run.profile_mode} · pin={run.pin_single_model ? "ON" : "OFF"} ·
              mode={run.execution_mode}
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {run.status === "running" && (
              <button className="btn sm" disabled={busy} onClick={() => act(() => api.pauseRun(run.id))}>
                일시정지
              </button>
            )}
            {(run.status === "paused" || run.status === "queued") && (
              <button className="btn sm primary" disabled={busy} onClick={() => act(() => api.resumeRun(run.id))}>
                재개
              </button>
            )}
            {(run.status === "running" || run.status === "paused") && (
              <button className="btn sm danger" disabled={busy} onClick={() => act(() => api.cancelRun(run.id))}>
                중단
              </button>
            )}
            {run.infra_error_trials > 0 && (
              <button
                className="btn sm primary"
                disabled={busy}
                onClick={() => act(() => api.retryRun(run.id, true))}
              >
                인프라 오류만 재시도 ({run.infra_error_trials})
              </button>
            )}
            <a
              className="btn sm"
              href={`/api/runs/${encodeURIComponent(run.id)}/report.html`}
              target="_blank"
              rel="noreferrer"
              style={{ textDecoration: "none" }}
            >
              정적 HTML 리포트
            </a>
          </div>
        </div>

        {error && <div className="error-banner" style={{ marginBottom: 10 }}>{error}</div>}

        <div className="kpi-grid">
          <div className="kpi">
            <div className="kpi-label">상태</div>
            <div className="kpi-val">{run.status}</div>
            <div className="kpi-sub">
              {run.completed_trials} / {run.total_trials} 완료 ({pct}%)
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">통과 (Passed)</div>
            <div className="kpi-val" style={{ color: "var(--good)" }}>
              {run.passed_trials}
            </div>
            <div className="kpi-sub">모델 평가 통과</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">모델 실패 (Failed)</div>
            <div className="kpi-val" style={{ color: "var(--bad)" }}>
              {run.failed_trials}
            </div>
            <div className="kpi-sub">테스트·편집·루프 실패</div>
          </div>
          <div className="kpi">
            <div className="kpi-label">인프라 오류 (분리 집계)</div>
            <div className="kpi-val" style={{ color: "var(--warn)" }}>
              {run.infra_error_trials}
            </div>
            <div className="kpi-sub">429·5xx·프록시·컨테이너</div>
          </div>
        </div>

        <div className="progress-track">
          <div className="progress-fill" style={{ width: `${pct}%` }} />
        </div>
      </div>

      {/* Overall / Per-Benchmark Model x Harness Comparison Matrix */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Model × Harness 비교 ({benchFilter === "ALL" ? "전체 종합" : benchFilter})</h3>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              className={`btn sm ${benchFilter === "ALL" ? "primary" : ""}`}
              onClick={() => setBenchFilter("ALL")}
            >
              전체
            </button>
            {run.benchmarks.map((bid) => (
              <button
                key={bid}
                className={`btn sm ${benchFilter === bid ? "primary" : ""}`}
                onClick={() => setBenchFilter(bid)}
              >
                {bid}
              </button>
            ))}
          </div>
        </div>
        <table>
          <thead>
            <tr>
              <th>타깃 (하네스 · 모델)</th>
              <th className="num">통과율 (Wilson 95% CI)</th>
              <th className="num">Mean@k (σ)</th>
              <th className="num">평균 / p95 시간</th>
              <th className="num">TTFT (p95)</th>
              <th className="num">tok/s</th>
              <th className="num">하네스 세금</th>
              <th className="num">토큰 / 해결당</th>
              <th className="num">툴/편집 오류율</th>
              <th className="num">인프라 오류</th>
            </tr>
          </thead>
          <tbody>
            {displayedCells.map((c) => (
              <tr key={`${c.benchmark_id}:${c.target_id}`}>
                <td>
                  <strong>{c.target_name}</strong>
                  <div className="sub">
                    {c.harness} · {c.model}
                  </div>
                </td>
                <td className="num">
                  <strong>{(c.pass_rate * 100).toFixed(1)}%</strong>
                  <span className="ci-bar" title={`95% CI: ${(c.wilson_low * 100).toFixed(1)}% ~ ${(c.wilson_high * 100).toFixed(1)}%`}>
                    <span
                      className="ci-range"
                      style={{
                        left: `${c.wilson_low * 100}%`,
                        width: `${Math.max(2, (c.wilson_high - c.wilson_low) * 100)}%`,
                      }}
                    />
                    <span className="ci-point" style={{ left: `${c.pass_rate * 100}%` }} />
                  </span>
                  <div className="sub">
                    {c.passed_trials}/{c.evaluated_trials} [{(c.wilson_low * 100).toFixed(1)}%,{" "}
                    {(c.wilson_high * 100).toFixed(1)}%]
                  </div>
                </td>
                <td className="num">
                  {(c.mean_at_k * 100).toFixed(1)}%
                  <div className="sub">σ {c.task_std.toFixed(2)}</div>
                </td>
                <td className="num">
                  {c.avg_duration_sec.toFixed(1)}s
                  <div className="sub">p95 {c.p95_duration_sec.toFixed(1)}s</div>
                </td>
                <td className="num">
                  {c.avg_ttft_ms != null ? `${c.avg_ttft_ms.toFixed(0)}ms` : "—"}
                  {c.p95_ttft_ms != null && <div className="sub">p95 {c.p95_ttft_ms.toFixed(0)}ms</div>}
                </td>
                <td className="num">{c.avg_tokens_per_sec != null ? c.avg_tokens_per_sec.toFixed(1) : "—"}</td>
                <td className="num">{(c.avg_system_prompt_bytes / 1024).toFixed(1)} KB</td>
                <td className="num">
                  {Math.round(c.avg_total_tokens).toLocaleString()}
                  <div className="sub">
                    {c.tokens_per_solved != null ? `${Math.round(c.tokens_per_solved).toLocaleString()} / solved` : "—"}
                  </div>
                </td>
                <td className="num">
                  {(c.tool_error_rate * 100).toFixed(1)}% / {(c.edit_error_rate * 100).toFixed(1)}%
                </td>
                <td className="num">{c.infra_error_trials}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Paired McNemar + Bootstrap 95% CI */}
      {matrix.pairwise.length > 0 && (
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">쌍대 비교 (Paired Bootstrap 95% CI · McNemar 유의성 검정)</h3>
          </div>
          <table>
            <thead>
              <tr>
                <th>범위</th>
                <th>비교 쌍 (A vs B)</th>
                <th className="num">공통 태스크</th>
                <th className="num">차이 (A - B · 95% Boot CI)</th>
                <th className="num">A 단독 / B 단독 통과</th>
                <th className="num">p-value</th>
              </tr>
            </thead>
            <tbody>
              {matrix.pairwise.map((p, i) => (
                <tr key={i}>
                  <td>{p.benchmark_id}</td>
                  <td>
                    {p.target_a} vs {p.target_b}
                  </td>
                  <td className="num">{p.shared_tasks}</td>
                  <td className="num">
                    <strong>
                      {(p.delta_pass_rate * 100 >= 0 ? "+" : "") + (p.delta_pass_rate * 100).toFixed(1)}%p
                    </strong>
                    <div className="sub">
                      [{(p.delta_ci_low * 100 >= 0 ? "+" : "") + (p.delta_ci_low * 100).toFixed(1)},{" "}
                      {(p.delta_ci_high * 100 >= 0 ? "+" : "") + (p.delta_ci_high * 100).toFixed(1)}]%p
                    </div>
                  </td>
                  <td className="num">
                    {p.a_only_pass} / {p.b_only_pass}
                  </td>
                  <td className="num">
                    {p.mcnemar_p_value.toFixed(4)}{" "}
                    <span className={`pill ${p.significant_005 ? "good" : ""}`}>
                      {p.significant_005 ? "p < 0.05" : "n.s."}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Per-Task Outcome Matrix */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">태스크별 결과 비교 ({filteredTasks.length}건)</h3>
          <input
            value={taskSearch}
            onChange={(e) => setTaskSearch(e.target.value)}
            placeholder="태스크 ID 검색..."
            style={{
              padding: "5px 10px",
              borderRadius: 8,
              border: "1px solid var(--border)",
              background: "var(--bg)",
              fontSize: 12,
            }}
          />
        </div>
        <table>
          <thead>
            <tr>
              <th>벤치마크 / 태스크</th>
              {targetIds.map((tid) => (
                <th key={tid} className="num">
                  {tid}
                </th>
              ))}
              <th className="num">나란히 비교</th>
            </tr>
          </thead>
          <tbody>
            {filteredTasks.map((row) => (
              <tr key={`${row.benchmark_id}:${row.task_id}`}>
                <td>
                  <strong>{row.task_id}</strong>
                  <div className="sub">{row.benchmark_id}</div>
                </td>
                {targetIds.map((tid) => {
                  const cell = row.targets[tid];
                  if (!cell) return <td key={tid} className="num">—</td>;
                  const cls =
                    cell.infra_errors > 0
                      ? "infra"
                      : cell.passed === cell.total && cell.total > 0
                        ? "pass"
                        : cell.statuses.includes("failed")
                          ? "fail"
                          : "";
                  const firstTrial = cell.trial_ids[0];
                  return (
                    <td key={tid} className="num">
                      <button
                        className={`task-cell-btn ${cls}`}
                        onClick={() => {
                          if (firstTrial) {
                            setCompareData(null);
                            setSelectedTrialId(firstTrial);
                          }
                        }}
                      >
                        {cell.infra_errors > 0
                          ? `INFRA(${cell.infra_errors})`
                          : `${cell.passed}/${cell.total}`}
                      </button>
                    </td>
                  );
                })}
                <td className="num">
                  <button
                    className="btn sm"
                    onClick={() => void openSideBySide(row.benchmark_id, row.task_id)}
                  >
                    Diff 비교
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {compareData && <SideBySideCompare data={compareData} onClose={() => setCompareData(null)} />}

      {/* Trace & Diff Inspector */}
      {traceDetail && (
        <div className="card">
          <div className="card-header">
            <div>
              <h3 className="card-title">
                트레이스 상세 · {traceDetail.trial.task_id} ({traceDetail.trial.target_id})
              </h3>
              <div className="sub">
                status={traceDetail.trial.status} · category={traceDetail.trial.failure_category} · metering=
                {traceDetail.trial.metrics.metering_source}
              </div>
            </div>
            <button className="btn sm" onClick={() => setTraceDetail(null)}>
              닫기
            </button>
          </div>
          {traceDetail.trial.failure_reason && (
            <div className="error-banner" style={{ marginBottom: 10 }}>
              {traceDetail.trial.failure_reason}
            </div>
          )}
          <div className="form-grid" style={{ marginBottom: 10 }}>
            <div>
              <div className="section-label">Diff 미리보기</div>
              <pre className="code-block">{traceDetail.trial.diff_excerpt || "(diff 없음)"}</pre>
            </div>
            <div>
              <div className="section-label">채점기 출력</div>
              <pre className="code-block">{traceDetail.trial.verifier_output || "(출력 없음)"}</pre>
            </div>
          </div>
          <div className="section-label">마스킹된 JSONL 실행 트레이스 ({traceDetail.events.length}건)</div>
          <pre className="code-block">
            {traceDetail.events.map((e) => JSON.stringify(e)).join("\n") || "(트레이스 이벤트 없음)"}
          </pre>
        </div>
      )}

      {/* Live SSE Event Log */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">실시간 이벤트 로그 (SSE)</h3>
          <span className="sub">{events.length} events</span>
        </div>
        <div className="log-box">
          {events.length === 0 ? (
            <div className="sub">이벤트 대기 중...</div>
          ) : (
            events.map((ev) => (
              <div key={ev.seq}>
                <span style={{ color: "var(--muted)" }}>#{ev.seq}</span> [{ev.kind}] {ev.message}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
