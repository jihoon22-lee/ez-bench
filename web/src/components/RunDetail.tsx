import { ProgressDetails } from "./ProgressDetails";
import { AdapterOptions } from "./AdapterOptions";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowUpRight,
  FileText,
  History,
  Pause,
  Play,
  RotateCw,
  Square,
} from "lucide-react";
import { api, runPath } from "../api";
import { useDebounce, useFeed, useTrials } from "../data";
import {
  decimal,
  duration,
  hashRun,
  isOpen,
  localTime,
  shortDigest,
  statuses,
} from "../lib";
import type { RunRecord, TrialRecord, TrialStatus } from "../types";
import {
  Alert,
  Elapsed,
  Empty,
  Harness,
  LiveTrials,
  Loading,
  Modal,
  Panel,
  Progress,
  RunSummary,
  Status,
} from "./UI";
import { RunEditActions, RunFlags } from "./Runs";
import { Metrics } from "./Metrics";
import { SideBySideCompare } from "./SideBySideCompare";

function RunActions({ run }: { run: RunRecord }) {
  const [confirm, setConfirm] = useState("");
  const cache = useQueryClient();
  const control = useMutation({
    mutationFn: (action: string) => api.control(run.id, action),
    onSuccess: (data) => {
      void cache.invalidateQueries({ queryKey: ["runs"] });
      void cache.invalidateQueries({ queryKey: ["history", run.id] });
      void cache.invalidateQueries({ queryKey: ["run", run.id] });
      setConfirm("");
      if (data.run_id && data.run_id !== run.id)
        window.location.hash = hashRun(data.run_id);
      if (data.run?.reanalysis_of) window.location.hash = hashRun(data.run.id);
    },
  });
  const original = !run.reanalysis_of;
  return (
    <>
      <div className="row">
        {original && !run.diagnostic_of && (
          <a
            className="btn"
            href={"#/new?source=" + encodeURIComponent(run.id)}
          >
            조건 복제
          </a>
        )}
        {run.status === "running" && (
          <button
            disabled={control.isPending}
            onClick={() => control.mutate("pause")}
          >
            <Pause />
            일시정지
          </button>
        )}
        {["queued", "paused"].includes(run.status) && (
          <button
            className="primary"
            disabled={control.isPending}
            onClick={() => setConfirm("resume")}
          >
            <Play />
            재개
          </button>
        )}
        {isOpen(run) && (
          <button
            disabled={control.isPending}
            onClick={() => setConfirm("cancel")}
          >
            <Square />
            실행 취소
          </button>
        )}
        {!isOpen(run) && original && run.metrics_version <= 2 && (
          <button
            disabled={control.isPending}
            onClick={() => control.mutate("reanalyze")}
          >
            <History />
            {control.isPending ? "분석 중" : "재분석본 만들기"}
          </button>
        )}
        {!isOpen(run) && original && run.infra_error_trials > 0 && (
          <button onClick={() => setConfirm("retry?infra_only=true")}>
            <RotateCw />
            인프라만 재시도
          </button>
        )}
        {!isOpen(run) &&
          original &&
          (run.failed_trials > 0 || run.status === "cancelled") && (
            <button onClick={() => setConfirm("retry?infra_only=false")}>
              실패 전체 재시도
            </button>
          )}
        <a
          className="btn"
          href={"/api" + runPath(run.id) + "/report.html"}
          target="_blank"
          rel="noreferrer"
        >
          <FileText />
          HTML 리포트
        </a>
        <a
          className="btn"
          href={"#/compare?run_id=" + encodeURIComponent(run.id)}
        >
          실행 비교
        </a>
        <RunEditActions
          run={run}
          onDeleted={() => (window.location.hash = "#/runs")}
        />
      </div>
      {run.source_run_id && (
        <small>
          복제 원본 <a href={hashRun(run.source_run_id)}>{run.source_run_id}</a>
        </small>
      )}
      {run.diagnostic_of && (
        <Alert tone="warn">
          실패 과제 재평가 · 원본 {run.diagnostic_of} · 최신 실측에서 제외
        </Alert>
      )}
      {!confirm && <Alert>{control.error?.message}</Alert>}
      {confirm && (
        <Modal
          title={
            confirm === "cancel"
              ? "실행 취소"
              : confirm === "resume"
                ? "실행 재개"
                : "선택한 트라이얼 재시도"
          }
          close={() => setConfirm("")}
        >
          <p>
            {confirm === "cancel"
              ? "진행 중인 트라이얼과 대기열을 취소합니다."
              : confirm === "resume"
                ? "대기 중인 트라이얼을 다시 시작합니다."
                : confirm.endsWith("true")
                  ? "인프라 오류로 끝난 트라이얼을 재실행합니다."
                  : "실패·인프라 오류·취소 과제를 별도 실행으로 재평가합니다. 원본 점수와 최신 실측은 유지됩니다."}
          </p>
          {confirm !== "cancel" && run.execution_mode !== "mock" && (
            <Alert tone="warn">실모델 호출 비용이 발생할 수 있습니다.</Alert>
          )}
          <Alert>{control.error?.message}</Alert>
          <div className="row end">
            <button onClick={() => setConfirm("")}>돌아가기</button>
            <button
              className={confirm === "cancel" ? "danger" : "primary"}
              disabled={control.isPending}
              onClick={() => control.mutate(confirm)}
            >
              확인
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

function TrialTable({ run }: { run: RunRecord }) {
  const [q, setQ] = useState("");
  const debouncedQ = useDebounce(q, 150);
  const [filter, setFilter] = useState("");
  const [target, setTarget] = useState("");
  const [category, setCategory] = useState("");
  const [bid, setBid] = useState("");
  const [sort, setSort] = useState("task");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<{
    trial: TrialRecord;
    compare: boolean;
  } | null>(null);
  const params = {
    q: debouncedQ,
    status: filter,
    category,
    target_id: target,
    benchmark_id: bid,
    sort,
    offset,
  };
  const page = useQuery({
    queryKey: ["run", run.id, "trials", "page", params],
    queryFn: () => api.trials(run.id, params),
  });
  const current = selected?.trial;
  const compare = useQuery({
    queryKey: ["run", run.id, "task", current?.benchmark_id, current?.task_id],
    queryFn: () =>
      api.compareTask(run.id, current!.benchmark_id, current!.task_id),
    enabled: !!selected?.compare,
    staleTime: 0,
  });
  const group = current
    ? selected?.compare
      ? (compare.data?.entries
          .map((e) => e.trial)
          .sort(
            (a, b) => Number(b.id === current.id) - Number(a.id === current.id),
          ) ?? [])
      : [current]
    : [];
  const matches = page.data?.trials ?? [];
  const total = page.data?.total ?? 0;
  const categories = page.data?.categories ?? (category ? [category] : []);
  return (
    <Panel
      title={
        <>
          트라이얼 <span className="count">{total}</span>
        </>
      }
    >
      <div
        className="row filters trial-filters"
        onChangeCapture={() => setOffset(0)}
      >
        <select
          aria-label="트라이얼 정렬"
          value={sort}
          onChange={(e) => setSort(e.target.value)}
        >
          <option value="task">과제순</option>
          <option value="duration">오래 걸린 순</option>
          <option value="recent">최근 변경순</option>
        </select>
        <input
          type="search"
          placeholder="과제 검색"
          aria-label="과제 검색"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        <select
          aria-label="타깃 필터"
          value={target}
          onChange={(e) => setTarget(e.target.value)}
        >
          <option value="">전체 타깃</option>
          {run.targets_snapshot.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </select>
        <select
          aria-label="벤치마크 필터"
          value={bid}
          onChange={(e) => setBid(e.target.value)}
        >
          <option value="">전체 벤치마크</option>
          {run.benchmarks.map((b) => (
            <option key={b}>{b}</option>
          ))}
        </select>
        <select
          aria-label="트라이얼 상태"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        >
          <option value="">모든 상태</option>
          {(
            [
              "passed",
              "failed",
              "infra_error",
              "running",
              "pending",
              "cancelled",
              "skipped",
            ] as TrialStatus[]
          ).map((s) => (
            <option value={s} key={s}>
              {statuses[s]}
            </option>
          ))}
        </select>
        <select
          aria-label="실패 유형"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        >
          <option value="">모든 실패 유형</option>
          {categories.map((c) => (
            <option key={c}>{c}</option>
          ))}
        </select>
      </div>
      <Alert>{(page.error || compare.error)?.message}</Alert>
      {page.isPending ? (
        <Loading />
      ) : matches.length ? (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>과제 / 벤치마크</th>
                <th>타깃</th>
                <th>결과</th>
                <th>회차</th>
                <th>시간</th>
                <th>턴</th>
                <th>토큰</th>
                <th>계측</th>
                <th>실패 유형</th>
                <th>비교</th>
              </tr>
            </thead>
            <tbody>
              {matches.map((t) => (
                <tr key={t.id}>
                  <td>
                    <button
                      className="link"
                      onClick={() => setSelected({ trial: t, compare: false })}
                    >
                      {t.task_id}
                    </button>
                    <small>{t.benchmark_id}</small>
                  </td>
                  <td>
                    <span className="row nowrap">
                      <Harness kind={t.harness} iconOnly />
                      {t.target_id}
                    </span>
                  </td>
                  <td>
                    <Status value={t.status} />
                    {t.diagnostics?.build_failed &&
                      !t.diagnostics.submission_issue && (
                        <small className="warn">빌드 실패 · 원인 미상</small>
                      )}
                    {!!t.diagnostics?.repeated_tool_name_errors && (
                      <small className="warn">
                        중복 도구명 오류{" "}
                        {t.diagnostics.repeated_tool_name_errors}건
                      </small>
                    )}
                    {t.adapter_status === "changed" && (
                      <small className="warn">어댑터 변경</small>
                    )}
                    {!!t.diagnostics?.warning_codes.length && (
                      <small className="warn">
                        경고 {t.diagnostics.warning_codes.length}
                        {t.diagnostics.submission_issue && " · 컴파일 오류"}
                        {t.diagnostics.warning_codes.includes(
                          "input_required",
                        ) && " · 입력 필요"}
                      </small>
                    )}
                  </td>
                  <td>{t.repeat_index + 1}</td>
                  <td>
                    {t.status === "running" ? (
                      <Elapsed start={t.started_at} />
                    ) : (
                      duration(t.metrics.duration_sec || null)
                    )}
                  </td>
                  <td>{t.metrics.turns || "—"}</td>
                  <td>{decimal(t.metrics.total_tokens || null)}</td>
                  <td>{t.telemetry_status}</td>
                  <td>
                    {t.failure_category === "none" ? "—" : t.failure_category}
                  </td>
                  <td>
                    <button
                      className="quiet"
                      onClick={() => setSelected({ trial: t, compare: true })}
                    >
                      나란히 보기
                      <ArrowUpRight />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty>표시할 트라이얼이 없습니다.</Empty>
      )}
      {(offset > 0 || total > 100) && (
        <div className="row">
          <button
            disabled={!offset || page.isPending}
            onClick={() => setOffset(Math.max(0, offset - 100))}
          >
            이전
          </button>
          <small>
            {Math.floor(offset / 100) + 1} /{" "}
            {Math.max(1, Math.ceil(total / 100))}
          </small>
          <button
            disabled={offset + 100 >= total || page.isPending}
            onClick={() => setOffset(offset + 100)}
          >
            다음
          </button>
        </div>
      )}
      {group.length > 0 && (
        <SideBySideCompare trials={group} close={() => setSelected(null)} />
      )}
    </Panel>
  );
}

function RunSettings({ run }: { run: RunRecord }) {
  const g = run.guardrails;
  return (
    <>
      <Panel title="실행 설정">
        <div className="form-row">
          <dl>
            <dt>재현 명세</dt>
            <dd>
              <a
                className="btn"
                href={"/api" + runPath(run.id) + "/manifest"}
                download={run.id + ".json"}
              >
                JSON 저장
              </a>
            </dd>
            <dt>실행 ID</dt>
            <dd>{run.id}</dd>
            <dt>프리셋</dt>
            <dd>{run.preset}</dd>
            <dt>실행 방식</dt>
            <dd>{run.execution_mode}</dd>
            <dt>프로필</dt>
            <dd>{run.profile_mode}</dd>
            <dt>단일 모델 고정</dt>
            <dd>{run.pin_single_model ? "사용" : "해제"}</dd>
            <dt>벤치마크</dt>
            <dd>{run.benchmarks.join(" · ")}</dd>
            <dt>계측 버전</dt>
            <dd>v{run.metrics_version}</dd>
          </dl>
          <dl>
            <dt>타임아웃</dt>
            <dd>
              {g.timeout_policy === "task_default"
                ? "과제 기본값"
                : g.timeout_policy === "multiplier"
                  ? g.timeout_multiplier + "배"
                  : g.task_timeout_sec + "초 상한"}
            </dd>
            <dt>네트워크</dt>
            <dd>{g.block_container_internet ? "폐쇄망" : "과제 기본값"}</dd>
            <dt>프록시 계측</dt>
            <dd>
              {!g.use_metering_proxy
                ? "해제"
                : g.strict_metering
                  ? "엄격"
                  : "부분 허용"}
            </dd>
            <dt>최대 동시 실행</dt>
            <dd>{g.default_concurrency}</dd>
            <dt>자동 재시도</dt>
            <dd>{g.max_infra_retries}회</dd>
            <dt>관측 턴 · 토큰 기준</dt>
            <dd>
              {g.max_turns} · {decimal(g.max_tokens)}
            </dd>
          </dl>
        </div>
        {run.notes && <p>{run.notes}</p>}
      </Panel>
      <Panel title="실행에 고정된 타깃">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>타깃</th>
                <th>모델</th>
                <th>추론</th>
                <th>Provider</th>
                <th>등록 버전</th>
                <th>어댑터 계획</th>
                <th>ELF 지문</th>
                <th>설정 지문</th>
                <th>동시 실행</th>
              </tr>
            </thead>
            <tbody>
              {run.targets_snapshot.map((t) => (
                <tr key={t.id}>
                  <td>
                    {t.name}
                    <small>{t.id}</small>
                  </td>
                  <td>{t.model}</td>
                  <td>{t.thinking_level || "기본"}</td>
                  <td>{t.ez_code_provider_id || "독립"}</td>
                  <td>{t.provider_version || "—"}</td>
                  <td>
                    <AdapterOptions snapshot={t.adapter_snapshot} />
                  </td>
                  <td title={t.binary_digest ?? ""}>
                    {shortDigest(t.binary_digest)}
                  </td>
                  <td title={t.config_digest ?? ""}>
                    {shortDigest(t.config_digest)}
                  </td>
                  <td>{Math.min(g.default_concurrency, t.concurrency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

const tabs = {
  metrics: "지표 분석",
  trials: "트라이얼",
  events: "이벤트",
  settings: "실행 설정",
};
export function RunDetail({ id, tab }: { id: string; tab: string }) {
  const chosen = Object.hasOwn(tabs, tab) ? tab : "metrics";
  const query = useQuery({
    queryKey: ["run", id, "summary"],
    queryFn: () => api.run(id),
    refetchInterval: (q) => (isOpen(q.state.data?.run) ? 10000 : false),
  });
  const run = query.data?.run;
  const open = isOpen(run);
  const trials = useTrials(id, open);
  const feed = useFeed(id, open);
  if (query.error)
    return (
      <>
        <a href="#/runs" className="text-link">
          <ArrowLeft /> 실행 기록
        </a>
        <Alert>{query.error.message}</Alert>
      </>
    );
  if (!run) return <Loading />;
  return (
    <>
      <div className="spread">
        <a href="#/runs" className="text-link muted">
          <ArrowLeft /> 실행 기록
        </a>
        {open && (
          <span className="server">
            <i className={"dot " + (feed.connected ? "good" : "")} />
            {feed.connected ? "실시간 연결" : "주기적 갱신"}
          </span>
        )}
      </div>
      <div className="stack tight">
        <div className="row">
          <Status value={run.status} />
          <RunFlags run={run} />
          <span className="sub">
            {localTime(run.created_at, true)} · {run.id}
          </span>
        </div>
        <div className="spread">
          <h1>{run.name}</h1>
          <RunActions run={run} />
        </div>
      </div>
      {run.notes && <small>{run.notes}</small>}
      <a
        className="text-link"
        href={
          "#/runs?family=" +
          encodeURIComponent(
            run.source_run_id ||
              run.diagnostic_of ||
              run.reanalysis_of ||
              run.id,
          )
        }
      >
        관련 실행 보기
      </a>
      {run.reanalysis_of && (
        <Alert tone="info">
          별도 재분석본입니다.{" "}
          <a className="text-link" href={hashRun(run.reanalysis_of)}>
            원본 열기
            <ArrowUpRight size={15} />
          </a>
        </Alert>
      )}
      {run.metrics_version < 2 && (
        <Alert tone="warn">
          이전 계측 방식의 기록입니다. 별도 분석본을 만들면 저장된 로그로 턴과
          토큰을 다시 계산합니다.
        </Alert>
      )}
      {run.status === "paused" && (
        <Alert tone="info">
          현재 트라이얼을 마친 뒤 새 과제 배정을 보류합니다.
        </Alert>
      )}
      <div className="panel summary">
        <RunSummary run={run} />
        {open && (
          <>
            <Progress run={run} />
            <ProgressDetails run={run} />
          </>
        )}
      </div>
      {open && <LiveTrials trials={trials.data?.trials ?? []} />}
      <nav className="tabs" aria-label="실행 상세">
        {Object.entries(tabs).map(([key, name]) => (
          <a
            key={key}
            aria-current={chosen === key ? "page" : undefined}
            href={hashRun(id, key)}
          >
            {name}
          </a>
        ))}
      </nav>
      {chosen === "metrics" && <Metrics run={run} />}
      {chosen === "settings" && <RunSettings run={run} />}
      {chosen === "trials" && <TrialTable run={run} key={run.id} />}
      {chosen === "events" && (
        <Panel
          title="최근 이벤트"
          meta={<span className="sub">최대 50건</span>}
        >
          {[...feed.events].reverse().map((e) => (
            <div className="event" key={e.seq}>
              <time>{localTime(e.created_at)}</time>
              <code>{e.kind}</code>
              <span>{e.message}</span>
            </div>
          ))}
          {!feed.events.length && <Empty>표시할 이벤트가 없습니다.</Empty>}
        </Panel>
      )}
    </>
  );
}
