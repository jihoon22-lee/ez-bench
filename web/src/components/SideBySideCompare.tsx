import type { TaskCompareResponse } from "../types";

interface Props {
  data: TaskCompareResponse;
  onClose: () => void;
}

export function SideBySideCompare({ data, onClose }: Props) {
  return (
    <div className="card">
      <div className="card-header">
        <div>
          <h3 className="card-title">
            태스크 나란히 비교 · {data.task_id} <span className="sub">({data.benchmark_id})</span>
          </h3>
          <div className="sub">
            동일 태스크에 대한 타깃별 패치 Diff · 채점 결과 · 실패 분류 · 효율성 지표를 한 화면에서 비교합니다.
          </div>
        </div>
        <button className="btn sm" onClick={onClose}>
          닫기
        </button>
      </div>

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
          gap: 12,
        }}
      >
        {data.entries.map(({ trial, events }) => {
          const pillTone =
            trial.status === "passed"
              ? "good"
              : trial.status === "infra_error"
                ? "warn"
                : trial.status === "failed"
                  ? "bad"
                  : "";
          return (
            <div
              key={trial.id}
              style={{
                border: "1px solid var(--border)",
                borderRadius: 8,
                padding: 12,
                background: "var(--bg)",
                display: "flex",
                flexDirection: "column",
                gap: 8,
                minWidth: 0,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div style={{ minWidth: 0 }}>
                  <strong style={{ fontSize: 13 }}>{trial.target_id}</strong>
                  <div className="sub">
                    {trial.harness} · {trial.model} (rep {trial.repeat_index + 1})
                  </div>
                </div>
                <span className={`pill ${pillTone}`}>
                  {trial.status}
                  {trial.failure_category !== "none" ? ` · ${trial.failure_category}` : ""}
                </span>
              </div>

              <div className="sub" style={{ display: "flex", flexWrap: "wrap", gap: 10 }}>
                <span>{trial.metrics.duration_sec.toFixed(1)}s</span>
                <span>turns {trial.metrics.turns}</span>
                <span>tokens {trial.metrics.total_tokens.toLocaleString()}</span>
                <span>tax {(trial.metrics.system_prompt_bytes / 1024).toFixed(1)}KB</span>
                <span>
                  edit err {trial.metrics.edit_errors}/{trial.metrics.edit_calls}
                </span>
              </div>

              {trial.failure_reason && <div className="error-banner">{trial.failure_reason}</div>}

              <div>
                <div className="section-label">Workspace Diff</div>
                <pre className="code-block" style={{ maxHeight: 160 }}>
                  {trial.diff_excerpt || "(diff 없음)"}
                </pre>
              </div>

              <div>
                <div className="section-label">채점기 출력</div>
                <pre className="code-block" style={{ maxHeight: 110 }}>
                  {trial.verifier_output || "(출력 없음)"}
                </pre>
              </div>

              <details>
                <summary className="sub" style={{ cursor: "pointer" }}>
                  마스킹된 JSONL 트레이스 ({events.length}건)
                </summary>
                <pre className="code-block" style={{ maxHeight: 160, marginTop: 6 }}>
                  {events.map((e) => JSON.stringify(e)).join("\n") || "(없음)"}
                </pre>
              </details>
            </div>
          );
        })}
      </div>
    </div>
  );
}
