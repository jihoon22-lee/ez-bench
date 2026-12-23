import { useState, type ReactNode } from "react";
import type { Chart, CellStats, Shape } from "../types";
import { decimal, pct, ratio } from "../lib";
import { Panel } from "./UI";

function Element({ item: s }: { item: Shape }) {
  const [x, y, w, h] = s.coords;
  const color = "var(--" + s.color + ")";
  const title = s.title ? <title>{s.title}</title> : null;
  switch (s.kind) {
    case "line":
      return (
        <line
          x1={x}
          x2={w}
          y1={y}
          y2={h}
          stroke={color}
          strokeWidth={s.size}
          strokeLinecap="round"
        >
          {title}
        </line>
      );
    case "circle":
      return (
        <circle cx={x} cy={y} r={s.size} fill={color}>
          {title}
        </circle>
      );
    case "rect":
      return (
        <rect x={x} y={y} width={w} height={h} rx={s.size} fill={color}>
          {title}
        </rect>
      );
    case "text":
      return (
        <text x={x} y={y} fontSize={s.size} textAnchor={s.anchor} fill={color}>
          {title}
          {s.content}
        </text>
      );
  }
}
export function Plot({ chart, action }: { chart: Chart; action?: ReactNode }) {
  return (
    <Panel title={chart.title} className="plot-card" meta={action}>
      <div className="plot-scroll">
        <svg
          role="img"
          aria-label={chart.title}
          className="plot"
          viewBox={"0 0 " + chart.width + " " + chart.height}
          style={{ minWidth: chart.width > 550 ? chart.width : undefined }}
        >
          <title>{chart.title}</title>
          <desc>{chart.note}</desc>
          {chart.items.map((s, i) => (
            <Element key={i} item={s} />
          ))}
        </svg>
      </div>
      {!!chart.legend.length && (
        <div className="row legend">
          {chart.legend.map(([color, label], i) => (
            <span key={i}>
              <i className="dot" style={{ color: "var(--" + color + ")" }} />
              {label}
            </span>
          ))}
        </div>
      )}
      <small>{chart.note}</small>
    </Panel>
  );
}
export function PrimaryPlots({ charts }: { charts: Chart[] }) {
  const [axis, setAxis] = useState("time");
  const forest = charts.find((c) => c.id === "forest");
  const scatter = charts.find((c) => c.id === axis);
  if (!forest || !scatter) return null;
  return (
    <div className="plots">
      <Plot chart={forest} />
      <Plot
        chart={scatter}
        action={
          <div className="segmented mini">
            <button
              aria-pressed={axis === "time"}
              onClick={() => setAxis("time")}
            >
              평균 시간
            </button>
            <button
              aria-pressed={axis === "solved"}
              onClick={() => setAxis("solved")}
            >
              해결당 토큰
            </button>
          </div>
        }
      />
    </div>
  );
}

export function CoverageTable({
  cells,
  strict,
}: {
  cells: CellStats[];
  strict: boolean;
}) {
  const incomplete = cells.some((c) => c.evaluated_trials > c.complete_trials);
  return (
    <Panel
      title="계측 범위"
      meta={
        <span className={"tag " + (incomplete ? "warn" : "")}>
          {strict ? "엄격 계측" : "부분 허용"}
        </span>
      }
    >
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>타깃</th>
              <th>프록시 관측 / 평가</th>
              <th>완전 계측</th>
              <th>프록시 완전 / 종료</th>
              <th>하네스 완전 / 종료</th>
              <th>효율 비교</th>
              <th>사용량</th>
              <th>TTFT</th>
              <th>tok/s</th>
              <th>TTFT 표본 / 생성</th>
              <th>HTTP</th>
              <th>재시도</th>
              <th>429</th>
              <th>5xx</th>
              <th>인증 오류</th>
              <th>비용 (USD)</th>
            </tr>
          </thead>
          <tbody>
            {cells.map((c) => (
              <tr key={c.target_id}>
                <td>{c.target_name}</td>
                <td>
                  {c.proxy_trials} / {c.evaluated_trials}
                </td>
                <td
                  className={
                    c.complete_trials === c.evaluated_trials ? "good" : "warn"
                  }
                >
                  {pct(ratio(c.complete_trials, c.evaluated_trials))}
                </td>
                <td>
                  {c.proxy_complete_trials ?? "—"} / {c.finished_trials}
                </td>
                <td>
                  {c.harness_complete_trials ?? "—"} / {c.finished_trials}
                </td>
                <td>{c.efficiency_trials}</td>
                <td>{c.usage_trials}</td>
                <td>{c.ttft_trials}</td>
                <td>{c.throughput_trials}</td>
                <td>
                  {c.ttft_samples} / {c.measured_requests}
                </td>
                <td>{c.http_requests}</td>
                <td>{c.http_retries}</td>
                <td>{c.http_429_count}</td>
                <td>{c.http_5xx_count}</td>
                <td>{c.http_auth_error_count}</td>
                <td>{decimal(c.total_cost_usd, 4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <small>
        완전 계측은 평가 건수, 프록시·하네스 완전은 인프라 오류를 포함한 종료
        건수가 분모입니다. HTTP 수치는 인프라 오류가 발생한 마지막 시도도
        포함합니다.{" "}
        {incomplete &&
          (strict
            ? "계측 불완전 트라이얼을 효율 비교에서 제외했습니다."
            : "일부 계측값이 없습니다. 지표별 표본 수를 확인하세요.")}
      </small>
    </Panel>
  );
}
