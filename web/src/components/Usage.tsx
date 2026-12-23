import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Cable, RefreshCw, ShieldCheck } from "lucide-react";
import { api, qs } from "../api";
import { useCatalog } from "../data";
import {
  decimal,
  launchUrl,
  localTime,
  ratio,
  pct,
  targetModels,
  targetsBySource,
} from "../lib";
import type { TargetSpec, UsageMetrics, UsageResponse } from "../types";
import { Alert, Empty, Loading, Metric, Panel, Title } from "./UI";

const cost = (metric: UsageMetrics) =>
  metric.pricedTurns && metric.cost != null
    ? "$" + decimal(metric.cost, 4)
    : "—";
const speed = (metric: UsageMetrics) =>
  metric.performance.genTokPerSec != null
    ? decimal(metric.performance.genTokPerSec)
    : metric.performance.estTokPerSec != null
      ? decimal(metric.performance.estTokPerSec) + " (추정)"
      : "—";

function UsageDetails({
  data,
  targets,
}: {
  data: UsageResponse;
  targets: TargetSpec[];
}) {
  const { totals: t, coverage, previous, range } = data;
  const peak = Math.max(...data.buckets.map((day) => day.total ?? 0), 1);
  const byModel = range.by === "model";
  return (
    <>
      <div className="metrics separated">
        <Metric
          label="총 토큰"
          value={decimal(t.total)}
          note={"이전 기간 " + decimal(previous.total)}
          tone="good"
        />
        <Metric
          label="대화 턴"
          value={decimal(t.turns)}
          note={"세션 " + decimal(t.sessions) + "건"}
        />
        <Metric
          label="평균 TTFT"
          value={decimal(t.performance.avgTtftMs) + " ms"}
          note={"평균 TTFA " + decimal(t.performance.avgTtfaMs) + " ms"}
        />
        <Metric
          label="집계된 비용"
          value={cost(t)}
          note={"가격 확인 " + pct(ratio(t.pricedTurns ?? 0, t.turns ?? 0))}
        />
      </div>
      <Panel
        title="일별 토큰 사용량"
        meta={
          <span className="sub">
            {range.from} – {range.to} · {range.tz}
          </span>
        }
      >
        {data.buckets.length && t.total ? (
          <div className="usage-days">
            <div className="day-bars">
              {data.buckets.map((day) => (
                <div
                  key={day.date}
                  title={day.date + " · " + decimal(day.total) + " 토큰"}
                  style={{ height: (100 * (day.total ?? 0)) / peak + "%" }}
                />
              ))}
            </div>
            <div className="spread">
              <small>{range.from}</small>
              <small>일 최대 {decimal(peak)} 토큰</small>
              <small>{range.to}</small>
            </div>
          </div>
        ) : (
          <Empty>이 기간에 수집된 사용량이 없습니다.</Empty>
        )}
      </Panel>
      <Panel
        title={byModel ? "모델별 사용량" : "Provider별 사용량"}
        meta={<span className="sub">{decimal(data.groups.length)}개 그룹</span>}
      >
        {data.groups.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{byModel ? "모델" : "Provider"}</th>
                  <th>턴</th>
                  <th>토큰</th>
                  <th>실측 턴</th>
                  <th>TTFT (ms)</th>
                  <th>TTFA (ms)</th>
                  <th>tok/s</th>
                  <th>비용</th>
                  <th>벤치마크</th>
                </tr>
              </thead>
              <tbody>
                {data.groups.map((g, i) => {
                  const pairs = targetsBySource(targets).filter(
                    (t) =>
                      t.linked &&
                      (byModel
                        ? targetModels(t).includes(g.key)
                        : t.ez_code_provider_id === g.key),
                  );
                  const link =
                    pairs.length === 1
                      ? launchUrl(pairs[0].id, byModel ? g.key : undefined)
                      : "#/targets?" + qs({ model: g.key });
                  return (
                    <tr key={g.key + i}>
                      <td>
                        <strong>{g.label || g.key}</strong>
                        {g.label && g.label !== g.key && <small>{g.key}</small>}
                      </td>
                      <td>{decimal(g.turns)}</td>
                      <td>{decimal(g.total)}</td>
                      <td>{decimal(g.performance.timedTurns)}</td>
                      <td>{decimal(g.performance.avgTtftMs)}</td>
                      <td>{decimal(g.performance.avgTtfaMs)}</td>
                      <td>{speed(g)}</td>
                      <td>{cost(g)}</td>
                      <td>
                        <a href={link} className="text-link">
                          {pairs.length === 1 ? "실행 설정" : "타깃 찾기"}
                          <ArrowRight size={14} />
                        </a>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>선택한 기준의 집계가 없습니다.</Empty>
        )}
      </Panel>
      <Panel title="계측 범위">
        <div className="form-row">
          <dl>
            <dt>입력 / 출력</dt>
            <dd>
              {decimal(t.input)} / {decimal(t.output)}
            </dd>
            <dt>캐시 읽기 / 쓰기</dt>
            <dd>
              {decimal(t.cacheRead)} / {decimal(t.cacheWrite)}
            </dd>
            <dt>추론 토큰</dt>
            <dd>{decimal(t.reasoning)}</dd>
            <dt>생성 속도 (tok/s)</dt>
            <dd>{speed(t)}</dd>
          </dl>
          <dl>
            <dt>수집 세션 / 전체</dt>
            <dd>
              {decimal(coverage.sessionsIngested)} /{" "}
              {decimal(coverage.sessionsTotal)}
            </dd>
            <dt>오프라인 / 읽기 실패</dt>
            <dd>
              {decimal(coverage.sessionsOffline)} /{" "}
              {decimal(coverage.sessionsUnreadable)}
            </dd>
            <dt>시간 계측 / 실시간 턴</dt>
            <dd>
              {decimal(t.performance.timedTurns)} /{" "}
              {decimal(t.performance.liveTurns)}
            </dd>
            <dt>가격 확인 턴</dt>
            <dd>{decimal(t.pricedTurns)}</dd>
          </dl>
        </div>
        <small>
          TTFT는 첫 토큰, TTFA는 첫 동작까지의 시간입니다. 실사용 집계는 대화
          조건과 표본이 벤치마크와 달라 별도로 표시합니다. — 는 미수집 값입니다.
        </small>
      </Panel>
    </>
  );
}

export function Usage() {
  const catalog = useCatalog();
  const daemon = catalog.data?.ez_code_daemon;
  const [by, setBy] = useState("provider");
  const [days, setDays] = useState("7");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [tz, setTz] = useState("Asia/Seoul");
  const params = days === "custom" ? { from, to, by, tz } : { days, by, tz };
  const ready = days !== "custom" || !!(from && to);
  const usage = useQuery({
    queryKey: ["usage", params],
    queryFn: () => api.usage(params),
    enabled: !!daemon?.connected && ready,
    retry: false,
  });
  const refresh = async () => {
    const current = await catalog.refetch();
    if (ready && current.data?.ez_code_daemon.connected) await usage.refetch();
  };
  return (
    <>
      <Title
        title="ez-code 실사용 통계"
        sub="평소에 사용한 모델과 하네스를 확인하고 벤치마크 타깃으로 연결하세요."
      >
        <button
          onClick={() => void refresh()}
          disabled={usage.isFetching || catalog.isFetching}
        >
          <RefreshCw />
          새로고침
        </button>
      </Title>
      <Panel
        title={
          <>
            <Cable />
            ez-code{" "}
            <span className={"badge " + (daemon?.connected ? "passed" : "")}>
              <i className="dot" />
              {daemon?.connected
                ? "연결됨"
                : daemon?.provider_count
                  ? "정적 참조"
                  : "독립 모드"}
            </span>
          </>
        }
        meta={
          <a className="text-link" href="#/targets">
            타깃 관리
            <ArrowRight size={16} />
          </a>
        }
      >
        <div className="spread">
          <p className="sub">
            {daemon?.transport === "disabled"
              ? "연동 꺼짐"
              : daemon?.transport === "unix"
                ? "Unix 소켓"
                : daemon?.transport === "http"
                  ? "HTTP"
                  : daemon?.provider_count
                    ? "providers.json"
                    : "연결 없음"}{" "}
            · Provider {daemon?.provider_count ?? 0}개 · 마지막 연결{" "}
            {localTime(daemon?.last_connected, true)}
          </p>
          <span className="state good">
            <ShieldCheck />
            읽기 전용
          </span>
        </div>
        {daemon?.features.length ? (
          <div className="row feature-list">
            {daemon.features.map((f) => (
              <span className="tag" key={f}>
                {f}
              </span>
            ))}
          </div>
        ) : null}
        <small>
          Provider와 모델, 집계된 사용량만 조회합니다. 프로젝트와 대화 내용은
          가져오지 않습니다.
        </small>
        <Alert tone="warn">{daemon?.error}</Alert>
      </Panel>
      {catalog.isPending ? (
        <Loading />
      ) : !daemon?.connected ? (
        <Panel>
          <Empty>
            실사용 통계는 ez-code Daemon 연결 시 사용할 수 있습니다. 독립 타깃과
            벤치마크 실행은 계속 사용할 수 있습니다.
          </Empty>
        </Panel>
      ) : (
        <>
          <div className="spread">
            <div className="segmented">
              {[
                ["provider", "Provider별"],
                ["model", "모델별"],
              ].map(([key, name]) => (
                <button
                  aria-pressed={by === key}
                  key={key}
                  onClick={() => setBy(key)}
                >
                  {name}
                </button>
              ))}
            </div>
            <div className="row filters">
              <select
                aria-label="집계 시간대"
                value={tz}
                onChange={(e) => setTz(e.target.value)}
              >
                {[
                  ...new Set([
                    "Asia/Seoul",
                    "UTC",
                    Intl.DateTimeFormat().resolvedOptions().timeZone,
                  ]),
                ].map((z) => (
                  <option key={z}>{z}</option>
                ))}
              </select>
              <select
                aria-label="집계 기간"
                value={days}
                onChange={(e) => setDays(e.target.value)}
              >
                <option value="7">최근 7일</option>
                <option value="30">최근 30일</option>
                <option value="custom">직접 지정</option>
              </select>
            </div>
          </div>
          {days === "custom" && (
            <div className="form-row">
              <label>
                시작일
                <input
                  type="date"
                  value={from}
                  onChange={(e) => setFrom(e.target.value)}
                />
              </label>
              <label>
                종료일
                <input
                  type="date"
                  value={to}
                  onChange={(e) => setTo(e.target.value)}
                />
              </label>
            </div>
          )}
          <Alert>{usage.error?.message}</Alert>
          {usage.isFetching && <Loading />}
          {ready && usage.data && (
            <UsageDetails
              data={usage.data}
              targets={catalog.data?.targets ?? []}
            />
          )}
        </>
      )}
    </>
  );
}
