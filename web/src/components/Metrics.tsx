import { PrimaryPlots, Plot, CoverageTable } from "./Charts";
import { Heatmap } from "./Heatmap";
import { useState } from "react";
import type { RunRecord } from "../types";
import { useMatrix } from "../data";
import { decimal, duration, pct } from "../lib";
import { Alert, Empty, Harness, Loading, Panel } from "./UI";

export function Metrics({ run }: { run: RunRecord }) {
  const [balanced, setBalanced] = useState(false);
  const [bid, setBid] = useState(
    run.benchmarks.length === 1 ? run.benchmarks[0] : "ALL",
  );
  const query = useMatrix(run.id, bid);
  if (query.error) return <Alert>{query.error.message}</Alert>;
  if (!query.data) return <Loading />;
  const matrix = query.data;
  const charts = matrix.charts ?? [];
  const cells =
    bid === "ALL"
      ? matrix.overall_by_target
      : matrix.cells.filter((c) => c.benchmark_id === bid);
  const pairs = (balanced ? matrix.balanced_pairwise : matrix.pairwise).filter(
    (p) => p.benchmark_id === bid,
  );
  const name = (target: string) =>
    cells.find((c) => c.target_id === target)?.target_name ?? target;
  return (
    <>
      <div className="spread">
        <h2>모델 × 하네스</h2>
        <select
          aria-label="벤치마크 범위"
          value={bid}
          onChange={(e) => setBid(e.target.value)}
        >
          {run.benchmarks.length > 1 && (
            <option value="ALL">전체 벤치마크</option>
          )}
          {run.benchmarks.map((b) => (
            <option key={b}>{b}</option>
          ))}
        </select>
      </div>
      <PrimaryPlots charts={charts} />
      <Panel title="타깃별 상세 지표">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>타깃</th>
                <th>통과 / 평가</th>
                <th>통과율</th>
                <th>Wilson 95% CI</th>
                <th>인프라</th>
                <th>평균 시간</th>
                <th>평균 턴</th>
                <th>TTFT (ms)</th>
                <th>tok/s</th>
                <th>평균 토큰</th>
                <th>해결당 토큰</th>
                <th>세금 (KB)</th>
                <th>도구 오류율</th>
                <th>편집 오류율</th>
                <th>mean@k</th>
                <th>pass@1</th>
                <th>반복 충족 / 유효 과제</th>
                <th>pass@{run.repeats}</th>
                <th>pass^{run.repeats}</th>
                <th>일관성</th>
                <th>시간 p50 / p95</th>
                <th>TTFT p50 / p95</th>
              </tr>
            </thead>
            <tbody>
              {cells.map((c) => (
                <tr key={c.target_id}>
                  <td>
                    <span className="row nowrap">
                      <Harness kind={c.harness} iconOnly />
                      <strong>{c.target_name}</strong>
                    </span>
                    <small>{c.model}</small>
                  </td>
                  <td>
                    {c.passed_trials} / {c.evaluated_trials}
                  </td>
                  <td className="good">
                    {c.evaluated_trials ? pct(c.pass_rate) : "—"}
                  </td>
                  <td>
                    {c.evaluated_trials
                      ? pct(c.wilson_low) + " – " + pct(c.wilson_high)
                      : "—"}
                  </td>
                  <td>{c.infra_error_trials}</td>
                  <td>{duration(c.avg_duration_sec)}</td>
                  <td>{decimal(c.avg_turns)}</td>
                  <td>{decimal(c.avg_ttft_ms)}</td>
                  <td>{decimal(c.avg_tokens_per_sec)}</td>
                  <td>{decimal(c.avg_total_tokens, 0)}</td>
                  <td>{decimal(c.tokens_per_solved, 0)}</td>
                  <td>
                    {c.avg_system_prompt_bytes != null
                      ? decimal(c.avg_system_prompt_bytes / 1024)
                      : "—"}
                  </td>
                  <td>{pct(c.tool_error_rate)}</td>
                  <td>{pct(c.edit_error_rate)}</td>
                  <td>{pct(c.mean_at_k)}</td>
                  <td>{pct(c.pass_at_1)}</td>
                  <td>
                    {c.complete_tasks} / {c.evaluated_tasks}
                  </td>
                  <td>{pct(c.pass_at_k)}</td>
                  <td>{pct(c.pass_all_k)}</td>
                  <td>{pct(c.consistency)}</td>
                  <td>
                    {decimal(c.p50_duration_sec)} /{" "}
                    {decimal(c.p95_duration_sec)}
                  </td>
                  <td>
                    {decimal(c.p50_ttft_ms)} / {decimal(c.p95_ttft_ms)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <small>
          인프라 오류는 통과율에서 제외합니다. — 는 미수집 또는 계산 불가입니다.
          반복 실행의 Wilson 구간은 개별 트라이얼 기준입니다. 반복 충족 과제에서
          pass@k는 한 번 이상, pass^k는 매번 통과한 비율입니다. 일관성은 모두
          성공하거나 모두 실패한 비율입니다.
        </small>
      </Panel>
      <div className="plots">
        {charts
          .filter((c) => ["tax", "usage", "tools", "failures"].includes(c.id))
          .map((c) => (
            <Plot key={c.id} chart={c} />
          ))}
      </div>
      <Panel title="응답 분포와 효율">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>타깃</th>
                <th>요청 TTFT 표본</th>
                <th>요청 TTFT 평균 / p50 / p90 / p95 / p99 (ms)</th>
                <th>tok/s p10 / p50</th>
                <th>준비 / 실행 / 채점 평균</th>
                <th>해결당 시간</th>
                <th>실패 토큰</th>
                <th>이전 시도 토큰</th>
                <th>캐시 읽기 비율</th>
              </tr>
            </thead>
            <tbody>
              {cells.map((c) => (
                <tr key={c.target_id}>
                  <td>{c.target_name}</td>
                  <td>{c.latency_samples}</td>
                  <td>
                    {c.request_latency
                      ? ["mean", "p50", "p90", "p95", "p99"]
                          .map((q) => decimal(c.request_latency?.[q]))
                          .join(" / ")
                      : "—"}
                  </td>
                  <td>
                    {decimal(c.p10_tokens_per_sec)} /{" "}
                    {decimal(c.p50_tokens_per_sec)}
                  </td>
                  <td>
                    {duration(c.avg_setup_sec)} / {duration(c.avg_agent_sec)} /{" "}
                    {duration(c.avg_verifier_sec)}
                  </td>
                  <td>{duration(c.seconds_per_solved)}</td>
                  <td>{decimal(c.failed_tokens, 0)}</td>
                  <td>{decimal(c.previous_tokens, 0)}</td>
                  <td>{pct(c.cache_read_ratio)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <small>
          요청 분포는 개별 스트리밍 응답 기준입니다. 해결당 시간은 효율 표본의
          전체 수행 시간을 통과 건수로 나눕니다.
        </small>
      </Panel>
      <CoverageTable cells={cells} strict={run.guardrails.strict_metering} />
      {cells.length > 1 && (
        <Panel title="같은 과제에서의 차이">
          {run.repeats > 1 && (
            <label className="row">
              <input
                type="checkbox"
                checked={balanced}
                onChange={(e) => setBalanced(e.target.checked)}
              />{" "}
              양쪽 모두 {run.repeats}회 평가한 과제만 비교
            </label>
          )}
          {pairs.length ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>타깃 A / B</th>
                    <th>공통 과제</th>
                    <th>A 통과율</th>
                    <th>B 통과율</th>
                    <th>차이 (A−B)</th>
                    <th>부트스트랩 95% CI</th>
                    <th>A만 통과</th>
                    <th>B만 통과</th>
                    <th>McNemar p</th>
                    <th>Holm p</th>
                    <th>A 우세 / 열세</th>
                  </tr>
                </thead>
                <tbody>
                  {pairs.map((p, i) => (
                    <tr key={i}>
                      <td>
                        {name(p.target_a)}
                        <small>{name(p.target_b)}</small>
                      </td>
                      <td>{p.shared_tasks}</td>
                      <td>{pct(p.a_pass_rate)}</td>
                      <td>{pct(p.b_pass_rate)}</td>
                      <td>{decimal(p.delta_pass_rate * 100)}%p</td>
                      <td>
                        {p.delta_ci_low == null || p.delta_ci_high == null
                          ? "—"
                          : decimal(p.delta_ci_low * 100) +
                            " ~ " +
                            decimal(p.delta_ci_high * 100) +
                            "%p"}
                      </td>
                      <td>{p.a_only_pass ?? "—"}</td>
                      <td>{p.b_only_pass ?? "—"}</td>
                      <td>{decimal(p.mcnemar_p_value, 5)}</td>
                      <td>{decimal(p.holm_p_value, 5)}</td>
                      <td>
                        {p.improved.length} / {p.regressed.length}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>양쪽 모두 평가가 끝난 공통 과제가 없습니다.</Empty>
          )}
          <small>
            과제마다 반복 평균을 구해 차이를 재표집합니다. 반복 실행은 McNemar
            검정을 생략하고, 과제가 하나면 구간을 표시하지 않습니다.
          </small>
        </Panel>
      )}
      <Heatmap
        rows={matrix.task_matrix.filter(
          (r) => bid === "ALL" || r.benchmark_id === bid,
        )}
        cells={cells}
        id={run.id}
      />
    </>
  );
}
