import { useState } from "react";
import type { RunRecord } from "../types";
import { useMatrix } from "../data";
import { decimal, duration, pct } from "../lib";
import { Alert, Empty, Harness, Loading, Panel } from "./UI";

export function Metrics({ run }: { run: RunRecord }) {
  const [bid, setBid] = useState(
    run.benchmarks.length === 1 ? run.benchmarks[0] : "ALL",
  );
  const query = useMatrix(run.id);
  if (query.error) return <Alert>{query.error.message}</Alert>;
  if (!query.data) return <Loading />;
  const matrix = query.data;
  const cells =
    bid === "ALL"
      ? matrix.overall_by_target
      : matrix.cells.filter((c) => c.benchmark_id === bid);
  const pairs = matrix.pairwise.filter((p) => p.benchmark_id === bid);
  const name = (target: string) =>
    cells.find((c) => c.target_id === target)?.target_name ?? target;
  return (
    <>
      <Panel
        title="모델 × 하네스"
        meta={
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
        }
      >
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
                    {c.avg_system_prompt_bytes
                      ? decimal(c.avg_system_prompt_bytes / 1024)
                      : "—"}
                  </td>
                  <td>{pct(c.tool_error_rate)}</td>
                  <td>{pct(c.edit_error_rate)}</td>
                  <td>{pct(c.mean_at_k)}</td>
                  <td>{pct(c.pass_at_1)}</td>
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
          인프라 오류는 통과율에서 제외합니다. 하네스 세금은 시스템 프롬프트
          바이트의 지표입니다.
        </small>
      </Panel>
      {cells.length > 1 && (
        <Panel title="같은 과제에서의 차이">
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
                        {decimal(p.delta_ci_low * 100)} ~{" "}
                        {decimal(p.delta_ci_high * 100)}%p
                      </td>
                      <td>{p.a_only_pass}</td>
                      <td>{p.b_only_pass}</td>
                      <td>{decimal(p.mcnemar_p_value, 5)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty>양쪽 모두 평가가 끝난 공통 과제가 없습니다.</Empty>
          )}
        </Panel>
      )}
    </>
  );
}
