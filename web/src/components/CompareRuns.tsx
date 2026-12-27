import { AdapterOptions } from "./AdapterOptions";
import { useEffect, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { FileText, RefreshCw, X } from "lucide-react";
import { api, qs } from "../api";
import { useDebounce, useRuns } from "../data";
import {
  decimal,
  duration,
  hashRun,
  isOpen,
  localTime,
  pct,
  shortDigest,
  toggle,
} from "../lib";
import type { CrossRun, Observation, RunRecord } from "../types";
import { Alert, Empty, Harness, Loading, Panel, Title, Status } from "./UI";
import { Plot } from "./Charts";

export function initialRuns(runs: RunRecord[]) {
  const seen = new Set<string>();
  const done = runs.filter((r) => {
    const origin = r.reanalysis_of || r.id;
    if (r.diagnostic_of || r.status !== "completed" || seen.has(origin))
      return false;
    seen.add(origin);
    return true;
  });
  const first = done[0];
  if (!first) return [];
  const second =
    done
      .slice(1)
      .find(
        (r) =>
          r.baseline &&
          r.execution_mode === first.execution_mode &&
          r.benchmarks.some((b) => first.benchmarks.includes(b)),
      ) ??
    done
      .slice(1)
      .find(
        (r) =>
          r.execution_mode === first.execution_mode &&
          r.benchmarks.some((b) => first.benchmarks.includes(b)),
      ) ??
    done[1];
  return second ? [first.id, second.id] : [first.id];
}
const excluded: Record<string, string> = {
  not_evaluated: "일부 타깃 미평가",
  unknown_checksum: "과제 지문 미기록",
  data_mismatch: "과제 내용·버전 불일치",
  mixed_execution: "실행 방식 혼합",
  same_origin: "원본 중복",
  diagnostic: "실패 재평가",
  incomplete_repeats: "반복 미충족",
};
const diff = (value: number) =>
  (value > 0 ? "+" : "") + decimal(value * 100) + "%p";

function Points({ data, common }: { data: CrossRun; common: boolean }) {
  const [sort, setSort] = useState("");
  const [onlyFull, setOnlyFull] = useState(false);
  const getCell = (p: Observation) =>
    common && p.common ? p.common : p.overall;
  function score(p: Observation) {
    const c = getCell(p);
    if (sort === "quality")
      return c.pass_rate == null ? Infinity : -c.pass_rate;
    if (sort === "speed") return c.avg_duration_sec ?? Infinity;
    if (sort === "tokens") return c.tokens_per_solved ?? Infinity;
    return 0;
  }
  const rows = data.points
    .filter(
      (p) =>
        !onlyFull ||
        (getCell(p).evaluated_trials > 0 &&
          getCell(p).complete_trials === getCell(p).evaluated_trials),
    )
    .sort((a, b) => score(a) - score(b));
  return (
    <Panel title={common ? "공통 과제 지표" : "전체 과제 지표"}>
      <div className="row">
        <select
          value={sort}
          aria-label="비교 결과 정렬"
          onChange={(e) => setSort(e.target.value)}
        >
          <option value="">실행 순서</option>
          <option value="quality">통과율 높은 순</option>
          <option value="speed">평균 시간 짧은 순</option>
          <option value="tokens">해결당 토큰 적은 순</option>
        </select>
        <label className="check">
          <input
            type="checkbox"
            checked={onlyFull}
            onChange={(e) => setOnlyFull(e.target.checked)}
          />
          완전 계측 행만
        </label>
      </div>
      {!rows.length && <small>조건에 맞는 결과가 없습니다.</small>}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>실행</th>
              <th>타깃</th>
              <th>통과 / 평가</th>
              <th>통과율</th>
              <th>전체 통과율</th>
              <th>평균 시간</th>
              <th>토큰 / 해결</th>
              <th>TTFT (ms)</th>
              <th>tok/s</th>
              <th>세금 (KB)</th>
              <th>인프라</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => {
              const cell = common && p.common ? p.common : p.overall;
              return (
                <tr key={p.run_id + "/" + p.target_id}>
                  <td>
                    <a className="text-link" href={hashRun(p.run_id)}>
                      R{p.position} · {p.run_name}
                    </a>
                    <small>{localTime(p.captured_at, true)}</small>
                  </td>
                  <td>
                    <span className="row nowrap">
                      <Harness kind={cell.harness} iconOnly />
                      {p.target_name}
                    </span>
                    <small>{cell.model}</small>
                  </td>
                  <td>
                    {cell.passed_trials} / {cell.evaluated_trials}
                  </td>
                  <td className="good">{pct(cell.pass_rate)}</td>
                  <td>{pct(p.overall.pass_rate)}</td>
                  <td>{duration(cell.avg_duration_sec)}</td>
                  <td>{decimal(cell.tokens_per_solved, 0)}</td>
                  <td>{decimal(cell.avg_ttft_ms)}</td>
                  <td>{decimal(cell.avg_tokens_per_sec)}</td>
                  <td>
                    {cell.avg_system_prompt_bytes == null
                      ? "—"
                      : decimal(cell.avg_system_prompt_bytes / 1024)}
                  </td>
                  <td>{cell.infra_error_trials}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <small>
        통과율은 평가된 트라이얼 기준입니다. 공통 과제는 모든 선택 타깃에 채점
        결과가 있고 내용 지문이 일치해야 합니다.
      </small>
    </Panel>
  );
}

function Deltas({ data }: { data: CrossRun }) {
  const rows = data.points.filter((p) => p.delta);
  if (!rows.length) return null;
  return (
    <Panel title="기준 실행 대비 차이">
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>타깃</th>
              <th>비교 / 기준</th>
              <th>공통 과제</th>
              <th>과제 평균 차이</th>
              <th>부트스트랩 95% CI</th>
              <th>McNemar p</th>
              <th>Holm p</th>
              <th>개선 / 하락</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => {
              const d = p.delta!;
              return (
                <tr key={p.run_id + "/" + p.target_id}>
                  <td>
                    {p.target_name}
                    <small>{p.overall.model}</small>
                  </td>
                  <td>
                    R{p.position} / R{1 + data.run_ids.indexOf(p.reference!)}
                  </td>
                  <td>{d.shared_tasks}</td>
                  <td
                    className={
                      d.delta_pass_rate > 0
                        ? "good"
                        : d.delta_pass_rate < 0
                          ? "bad"
                          : ""
                    }
                  >
                    {diff(d.delta_pass_rate)}
                  </td>
                  <td>
                    {d.delta_ci_low == null || d.delta_ci_high == null
                      ? "—"
                      : diff(d.delta_ci_low) + " ~ " + diff(d.delta_ci_high)}
                  </td>
                  <td>{decimal(d.mcnemar_p_value, 5)}</td>
                  <td>{decimal(d.holm_p_value, 5)}</td>
                  <td>
                    <details>
                      <summary>
                        {d.improved.length} / {d.regressed.length}
                      </summary>
                      {["개선", "하락"].map((label, i) => (
                        <div key={label}>
                          <strong>{label}</strong>
                          {(i ? d.regressed : d.improved).map(([b, t]) => (
                            <small key={b + "/" + t}>
                              {b} · {t}
                            </small>
                          ))}
                        </div>
                      ))}
                    </details>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <small>
        고정한 기준 실행 또는 각 시리즈의 첫 실행을 기준으로 과제별 평균 차이를
        구합니다. 공통 과제가 하나면 구간을 표시하지 않습니다. 반복 실행은
        McNemar 검정을 생략합니다.
      </small>
    </Panel>
  );
}

function Conditions({ points }: { points: Observation[] }) {
  return (
    <Panel title="실행별 고정 조건">
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>타깃</th>
              <th>실행 방식</th>
              <th>프로필</th>
              <th>등록 버전</th>
              <th>실행 버전</th>
              <th>어댑터 계획</th>
              <th>추론</th>
              <th>단일 모델</th>
              <th>반복</th>
              <th>한도 (초)</th>
              <th>네트워크</th>
              <th>데이터셋</th>
              <th>ELF 지문</th>
              <th>설정 지문</th>
              <th>계측</th>
            </tr>
          </thead>
          <tbody>
            {points.map((p) => (
              <tr key={p.run_id + "/" + p.target_id}>
                <td>
                  R{p.position} · {p.target_name}
                  <small>{p.target_id}</small>
                </td>
                <td>{p.source}</td>
                <td>{p.profile}</td>
                <td>{p.provider_version || "—"}</td>
                <td>{p.harness_versions.join(", ") || "—"}</td>
                <td>
                  <AdapterOptions snapshot={p.adapter_snapshot} />
                </td>
                <td>{p.thinking || "기본"}</td>
                <td>{p.pin_single_model ? "고정" : "해제"}</td>
                <td>{p.repeats}</td>
                <td>
                  {decimal(p.min_timeout_sec)} – {decimal(p.max_timeout_sec)}
                  <small>{p.timeout_policy}</small>
                </td>
                <td>{p.networks.join(" · ")}</td>
                <td>{p.datasets.join(", ")}</td>
                <td title={p.binary_digest ?? ""}>
                  {shortDigest(p.binary_digest)}
                </td>
                <td title={p.config_digest ?? ""}>
                  {shortDigest(p.config_digest)}
                </td>
                <td>
                  v{p.metrics_version} ·{" "}
                  {p.strict_metering ? "엄격" : "부분 허용"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function Result({
  data,
  common,
  setCommon,
}: {
  data: CrossRun;
  common: boolean;
  setCommon: (b: boolean) => void;
}) {
  const [metric, setMetric] = useState("pass_rate");
  const plot = data.charts.find((c) => c.id === metric) ?? data.charts[0];
  const matched = common && data.common_tasks > 0;
  return (
    <>
      <Panel
        title={
          <>
            공통 과제{" "}
            <span className="count">
              {data.common_tasks} / {data.union_tasks}
            </span>
          </>
        }
        meta={
          <div className="segmented">
            <button
              disabled={!data.common_tasks}
              aria-pressed={matched}
              onClick={() => setCommon(true)}
            >
              공통 과제
            </button>
            <button aria-pressed={!matched} onClick={() => setCommon(false)}>
              전체 과제
            </button>
          </div>
        }
      >
        <div className="stack tight">
          {Object.values(data.exclusions).some(Boolean) && (
            <div className="row">
              {Object.entries(data.exclusions).map(
                ([k, v]) =>
                  v > 0 && (
                    <span key={k} className="tag">
                      {excluded[k] || k} {v}건
                    </span>
                  ),
              )}
            </div>
          )}
          {data.changes.length > 0 && (
            <div className="row">
              <span className="sub">변경된 조건</span>
              {data.changes.map((s) => (
                <span className="tag" key={s}>
                  {s}
                </span>
              ))}
            </div>
          )}
          <Alert tone="warn">{data.warnings.join("\n")}</Alert>
        </div>
      </Panel>
      <div className="trend-grid">
        {plot && (
          <Plot
            chart={plot}
            action={
              <select
                aria-label="비교 지표"
                value={metric}
                onChange={(e) => setMetric(e.target.value)}
              >
                {data.charts.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.title.replace(" 추이", "")}
                  </option>
                ))}
              </select>
            }
          />
        )}
        <Panel title="실행 순서" className="timeline-list">
          {data.run_ids.map((id, i) => {
            const point = data.points.find((p) => p.run_id === id)!;
            return (
              <a key={id} className="row nowrap" href={hashRun(id)}>
                <span className="hmark pi">R{i + 1}</span>
                <div>
                  <strong>{point.run_name}</strong>
                  <small>
                    {localTime(point.captured_at, true)} · {point.profile}{" "}
                    {point.reanalysis_of ? "· 재분석" : ""}
                  </small>
                </div>
              </a>
            );
          })}
        </Panel>
      </div>
      <Points data={data} common={matched} />
      <Deltas data={data} />
      <Conditions points={data.points} />
    </>
  );
}

function Selection({
  initial,
  params,
}: {
  initial: string[];
  params: URLSearchParams;
}) {
  const [selected, setSelected] = useState(initial);
  const [picks, setPicks] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      params
        .getAll("pick")
        .map((p) => [p.split(":")[0], p.slice(p.indexOf(":") + 1)]),
    ),
  );
  const [mode, setMode] = useState(params.has("pick") ? "pick" : "all");
  const [bid, setBid] = useState(params.get("benchmark_id") || "");
  const [complete, setComplete] = useState(
    params.get("require_complete") === "true",
  );
  const [common, setCommon] = useState(params.get("common") !== "false");
  const [search, setSearch] = useState("");
  const q = useDebounce(search);
  const runs = useRuns({ q, limit: 100 });
  const queries = useQueries({
    queries: selected.map((id) => ({
      queryKey: ["run", id, "summary"],
      queryFn: () => api.run(id),
    })),
  });
  const chosen = queries.flatMap((r) => (r.data ? [r.data.run] : []));
  const available =
    chosen[0]?.benchmarks.filter((b) =>
      chosen.every((r) => r.benchmarks.includes(b)),
    ) ?? [];
  const fetchError = queries.find((q) => q.error)?.error;
  const pick =
    mode === "pick"
      ? chosen.map((r) => r.id + ":" + (picks[r.id] || r.target_ids[0]))
      : [];
  const request = {
    run_id: selected,
    pick,
    benchmark_id: bid,
    common,
    require_complete: complete,
  };
  const query = qs(request);
  const ready = selected.length >= 2 && selected.length === chosen.length;
  const comparison = useQuery({
    queryKey: ["comparison", query],
    queryFn: () => api.compare(request),
    enabled: ready,
    retry: false,
    refetchInterval: chosen.some(isOpen) ? 15000 : false,
  });
  const add = (id: string) => {
    setSelected(toggle(selected, id));
    setBid("");
    setSearch("");
  };
  useEffect(() => {
    if (selected.length === chosen.length)
      window.history.replaceState(null, "", "#/compare?" + query);
  }, [query, selected.length, chosen.length]);
  return (
    <>
      <Title
        title="실행 비교"
        sub="모델, 하네스 버전, 프로필을 바꿨을 때 같은 과제에서 나타난 변화를 확인하세요."
      >
        {ready && (
          <button
            className="icon"
            aria-label="비교 새로고침"
            onClick={() => void comparison.refetch()}
          >
            <RefreshCw />
          </button>
        )}
        {ready && comparison.data && (
          <a
            className="btn"
            href={"/api/compare-runs/report.html?" + query}
            target="_blank"
            rel="noreferrer"
          >
            <FileText />
            비교 리포트
          </a>
        )}
      </Title>
      <Panel
        title={
          <>
            비교 대상 <span className="count">{selected.length}</span>
          </>
        }
        meta={
          <div className="segmented">
            <button
              aria-pressed={mode === "all"}
              onClick={() => setMode("all")}
            >
              동일 ID 추적
            </button>
            <button
              aria-pressed={mode === "pick"}
              onClick={() => setMode("pick")}
            >
              직접 매칭
            </button>
          </div>
        }
      >
        <div className="stack">
          <div className="form-row">
            <label>
              실행 검색
              <input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="이름, 벤치마크, 타깃 ID"
              />
            </label>
            <label>
              실행 추가
              <select
                aria-label="실행 추가"
                value=""
                onChange={(e) => add(e.target.value)}
              >
                <option value="">비교할 실행 선택</option>
                {runs.data?.runs
                  .filter((r) => !selected.includes(r.id))
                  .map((r) => (
                    <option value={r.id} key={r.id}>
                      {r.name} · {localTime(r.created_at, true)}
                    </option>
                  ))}
              </select>
            </label>
          </div>
          <Alert>{(runs.error || fetchError)?.message}</Alert>
          <div className="stack tight">
            {selected.map((id) => {
              const r = chosen.find((r) => r.id === id);
              return (
                <div key={id} className="compare-pick">
                  <div className="shrink">
                    <strong>{r?.name || id}</strong>
                    <small>
                      {r && localTime(r.started_at ?? r.created_at, true)} ·{" "}
                      {id}
                    </small>
                  </div>
                  {r && <Status value={r.status} />}
                  {r && mode === "pick" ? (
                    <select
                      aria-label={r.name + " 타깃"}
                      value={picks[id] || r.target_ids[0]}
                      onChange={(e) =>
                        setPicks({ ...picks, [id]: e.target.value })
                      }
                    >
                      {r.targets_snapshot.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.name} · {t.model}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <span className="sub">{r?.target_ids.length}개 타깃</span>
                  )}
                  <button
                    className="icon"
                    aria-label={id + " 제외"}
                    onClick={() => add(id)}
                  >
                    <X />
                  </button>
                </div>
              );
            })}
          </div>
          <div className="spread">
            <small>
              {mode === "all"
                ? "같은 타깃 ID를 연결합니다. ID가 달라졌다면 직접 매칭하세요."
                : "실행별로 한 타깃을 직접 선택해 비교합니다."}
            </small>
            {available.length > 0 && (
              <select
                aria-label="공통 벤치마크"
                value={bid}
                onChange={(e) => setBid(e.target.value)}
              >
                <option value="">모든 벤치마크</option>
                {available.map((b) => (
                  <option key={b}>{b}</option>
                ))}
              </select>
            )}
          </div>
        </div>
      </Panel>
      {selected.length < 2 ? (
        <Empty>실행 기록을 두 개 이상 선택하세요.</Empty>
      ) : (!ready && !fetchError) || (ready && comparison.isPending) ? (
        <Loading />
      ) : null}
      {ready && <Alert>{comparison.error?.message}</Alert>}
      {ready && comparison.data && (
        <>
          <label className="row">
            <input
              type="checkbox"
              checked={complete}
              onChange={(e) => {
                setComplete(e.target.checked);
                setCommon(true);
              }}
            />{" "}
            동일 반복 충족 과제만 비교 · {comparison.data.balanced_tasks}개
          </label>
          <Result
            data={comparison.data}
            common={common}
            setCommon={setCommon}
          />
        </>
      )}
    </>
  );
}
export function CompareRuns({ params }: { params: URLSearchParams }) {
  const runs = useRuns({ limit: 100, status: "completed" });
  const pinned = useRuns({ limit: 1, baseline: true, status: "completed" });
  if (runs.error || pinned.error)
    return <Alert>{(runs.error ?? pinned.error)?.message}</Alert>;
  if (!runs.data || !pinned.data) return <Loading />;
  return (
    <Selection
      initial={
        params.has("run_id")
          ? [...new Set(params.getAll("run_id"))]
          : initialRuns([...runs.data.runs, ...pinned.data.runs])
      }
      params={params}
    />
  );
}
