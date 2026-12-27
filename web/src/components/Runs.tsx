import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  Pencil,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import { ProgressDetails } from "./ProgressDetails";
import { LatestResults } from "./LatestResults";
import { api, qs } from "../api";
import { useDebounce, useFeed, useMatrix, useRuns, useTrials } from "../data";
import {
  decimal,
  hashRun,
  isOpen,
  localTime,
  pct,
  ratio,
  statuses,
} from "../lib";
import type { RunRecord, RunStatus } from "../types";
import {
  Alert,
  Empty,
  Harness,
  LiveTrials,
  Loading,
  Modal,
  Panel,
  Progress,
  RunLink,
  RunSummary,
  Status,
  Title,
} from "./UI";

function EditRun({
  run,
  mode,
  close,
  onDeleted,
}: {
  run: RunRecord;
  mode: "edit" | "delete";
  close: () => void;
  onDeleted?: () => void;
}) {
  const [name, setName] = useState(run.name);
  const [favorite, setFavorite] = useState(run.favorite ?? false);
  const [baseline, setBaseline] = useState(run.baseline ?? false);
  const [tags, setTags] = useState(run.tags?.join(", ") ?? "");
  const [notes, setNotes] = useState(run.notes ?? "");
  const cache = useQueryClient();
  const remove = mode === "delete";
  const change = useMutation({
    mutationFn: () =>
      remove
        ? api.remove(run.id)
        : api.rename(run.id, name, {
            favorite,
            baseline,
            tags: tags.split(","),
            notes,
          }),
    onSuccess: () => {
      if (remove) {
        onDeleted?.();
        cache.removeQueries({ queryKey: ["run", run.id] });
        void cache.invalidateQueries({ queryKey: ["latest-results"] });
      } else void cache.invalidateQueries({ queryKey: ["run", run.id] });
      void cache.invalidateQueries({ queryKey: ["runs"] });
      void cache.invalidateQueries({ queryKey: ["comparison"] });
      close();
    },
  });
  return (
    <Modal title={remove ? "실행 기록 삭제" : "실행 정보 수정"} close={close}>
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          change.mutate();
        }}
      >
        {remove ? (
          <>
            <strong>{run.name}</strong>
            <p>
              실행과 트라이얼, 시도별 결과를 DB에서 삭제합니다. 이 작업은 되돌릴
              수 없습니다. 디스크에 저장된 트레이스와 리포트는 보존합니다.
            </p>
          </>
        ) : (
          <label>
            실행 이름
            <input
              autoFocus
              required
              maxLength={160}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
        )}
        {!remove && (
          <>
            <label>
              태그
              <input
                value={tags}
                onChange={(e) => setTags(e.target.value)}
                placeholder="쉼표로 구분"
              />
            </label>
            <label>
              메모
              <textarea
                rows={3}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </label>
            <div className="row">
              <label className="check">
                <input
                  type="checkbox"
                  checked={favorite}
                  onChange={(e) => setFavorite(e.target.checked)}
                />
                즐겨찾기
              </label>
              {run.status === "completed" &&
                !run.reanalysis_of &&
                !run.diagnostic_of && (
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={baseline}
                      onChange={(e) => setBaseline(e.target.checked)}
                    />
                    비교 기준으로 고정
                  </label>
                )}
            </div>
          </>
        )}
        <Alert>{change.error?.message}</Alert>
        <div className="row end">
          <button type="button" onClick={close}>
            취소
          </button>
          <button
            className={remove ? "danger" : "primary"}
            disabled={(!remove && !name.trim()) || change.isPending}
          >
            {remove ? "기록 삭제" : "저장"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

type EditTarget = { mode: "edit" | "delete"; run: RunRecord };

export function RunEditActions({
  onEdit,
  run,
  onDeleted,
}: {
  run: RunRecord;
  onEdit?: (target: EditTarget) => void;
  onDeleted?: () => void;
}) {
  const [mode, setMode] = useState<"edit" | "delete" | null>(null);
  return (
    <div className="row edit-actions">
      <button
        className="icon"
        title="이름 수정"
        aria-label={run.name + " 이름 수정"}
        onClick={() =>
          onEdit ? onEdit({ run, mode: "edit" }) : setMode("edit")
        }
      >
        <Pencil />
      </button>
      {!isOpen(run) && (
        <button
          className="icon remove"
          title="기록 삭제"
          aria-label={run.name + " 기록 삭제"}
          onClick={() =>
            onEdit ? onEdit({ run, mode: "delete" }) : setMode("delete")
          }
        >
          <Trash2 />
        </button>
      )}
      {mode && (
        <EditRun
          run={run}
          close={() => setMode(null)}
          mode={mode}
          onDeleted={onDeleted}
        />
      )}
    </div>
  );
}

export function RunFlags({ run }: { run: RunRecord }) {
  return (
    <>
      {run.baseline && <span className="tag good">기준</span>}
      {run.favorite && <span className="tag warn">★ 즐겨찾기</span>}
      {run.diagnostic_of && <span className="tag warn">실패 재평가</span>}
      {run.tags?.map((tag) => (
        <span className="tag" key={tag}>
          #{tag}
        </span>
      ))}
      {run.execution_mode === "mock" && <span className="tag">모의</span>}
      {run.reanalysis_of && <span className="tag info-text">재분석</span>}
      {run.metrics_version < 2 && <span className="tag">v1 계측</span>}
    </>
  );
}

function RunRows({
  runs,
  manage,
}: {
  runs: RunRecord[];
  manage?: (target: EditTarget) => void;
}) {
  return (
    <div className="run-list">
      {runs.map((run) => (
        <div className="run-row" key={run.id}>
          <div className="shrink">
            <a className="run-link" href={hashRun(run.id)}>
              {run.name}
            </a>
            <div className="sub row">
              <span>{run.benchmarks.join(" · ")}</span>
              <span>{run.target_ids.length}개 타깃</span>
              <RunFlags run={run} />
            </div>
          </div>
          <Status value={run.status} />
          <div className="progress-label">
            <span>
              {run.completed_trials} / {run.total_trials}
            </span>
            <Progress run={run} />
          </div>
          <strong className="rate">
            {pct(
              ratio(run.passed_trials, run.passed_trials + run.failed_trials),
            )}
            <small>통과율</small>
          </strong>
          <time title={run.created_at}>{localTime(run.created_at, true)}</time>
          {manage ? (
            <RunEditActions run={run} onEdit={manage} />
          ) : (
            <a
              className="icon desktop"
              href={hashRun(run.id)}
              aria-label={run.name + " 열기"}
            >
              <ChevronRight />
            </a>
          )}
        </div>
      ))}
    </div>
  );
}

function Verdicts({ run }: { run: RunRecord }) {
  const parts = [
    ["통과", run.passed_trials, "var(--green)"],
    ["실패", run.failed_trials, "var(--red)"],
    ["인프라 오류", run.infra_error_trials, "var(--amber)"],
    [
      "기타 · 미완료",
      run.total_trials -
        run.passed_trials -
        run.failed_trials -
        run.infra_error_trials,
      "var(--muted)",
    ],
  ] as const;
  let offset = 0;
  return (
    <Panel title="결과 분포">
      <div className="verdicts">
        <svg
          viewBox="0 0 134 134"
          role="img"
          aria-label="전체 트라이얼 중 상태별 비중"
        >
          <circle
            cx="67"
            cy="67"
            r="56"
            fill="none"
            stroke="var(--line)"
            strokeWidth="12"
          />
          {parts.map(([name, n, color]) => {
            const amount = (n * 100) / (run.total_trials || 1);
            const start = offset;
            offset += amount;
            return (
              n > 0 && (
                <circle
                  key={name}
                  cx="67"
                  cy="67"
                  r="56"
                  strokeWidth="12"
                  stroke={color}
                  transform="rotate(-90 67 67)"
                  fill="none"
                  pathLength="100"
                  strokeDasharray={
                    Math.max(
                      amount * 0.7,
                      amount - (amount === 100 ? 0 : 0.7),
                    ) + " 100"
                  }
                  strokeDashoffset={-start}
                >
                  <title>
                    {name} {n}건
                  </title>
                </circle>
              )
            );
          })}
          <text
            x="67"
            y="67"
            textAnchor="middle"
            fill="var(--text)"
            fontSize="26"
            fontWeight="700"
          >
            {decimal(run.total_trials)}
          </text>
          <text
            x="67"
            y="85"
            textAnchor="middle"
            fill="var(--muted)"
            fontSize="11"
          >
            트라이얼
          </text>
        </svg>
        <div>
          {parts.map(([label, n, color]) => (
            <div className="spread" key={label}>
              <span>
                <i className="dot" style={{ color }} />
                {label}
              </span>
              <strong>{n}</strong>
            </div>
          ))}
        </div>
      </div>
    </Panel>
  );
}

function Highlight({ run }: { run: RunRecord }) {
  const live = isOpen(run);
  const matrix = useMatrix(run.id);
  const trials = useTrials(run.id, live);
  useFeed(run.id, live);
  return (
    <>
      <Panel
        className="highlight"
        title={
          <>
            <Status value={run.status} />
            <a href={hashRun(run.id)}>{run.name}</a>
            <RunFlags run={run} />
          </>
        }
        meta={<RunLink id={run.id} />}
      >
        <div className="sub row">
          <span>{localTime(run.created_at, true)}</span>
          <span>{run.benchmarks.join(" · ")}</span>
          <span>
            {run.profile_mode === "stock" ? "순정 프로필" : "사용자 프로필"}
          </span>
        </div>
        <RunSummary run={run} />
        {live && (
          <>
            <Progress run={run} />
            <ProgressDetails run={run} />
          </>
        )}
      </Panel>
      {live && <LiveTrials trials={trials.data?.trials ?? []} />}
      <div className="overview-grid">
        <Panel
          className="scoreboard"
          title="타깃별 통과율"
          meta={
            <a className="text-link" href={hashRun(run.id, "metrics")}>
              지표 분석
              <ArrowUpRight size={15} />
            </a>
          }
        >
          <Alert>{matrix.error?.message}</Alert>
          {matrix.isPending && <Loading />}
          {matrix.data?.overall_by_target.map((c) => (
            <div className="score-row" key={c.target_id}>
              <div className="row shrink">
                <Harness kind={c.harness} iconOnly />
                <div className="shrink">
                  <strong>{c.target_name}</strong>
                  <small>{c.model}</small>
                </div>
              </div>
              <div className="progress">
                <span
                  className={c.harness}
                  style={{ width: pct(c.pass_rate ?? 0) }}
                />
              </div>
              <span>
                {c.passed_trials} / {c.evaluated_trials}
              </span>
              <strong>{c.evaluated_trials ? pct(c.pass_rate) : "—"}</strong>
            </div>
          ))}
        </Panel>
        <Verdicts run={run} />
      </div>
    </>
  );
}

export function Overview() {
  const recent = useRuns({ limit: 5 });
  const active = useRuns({ status: "running", limit: 5 });
  const top = active.data?.runs[0] ?? recent.data?.runs[0];
  return (
    <>
      <Title
        title="벤치마크 개요"
        sub={
          top
            ? active.data?.total
              ? "진행 중인 실행 " +
                active.data.total +
                "건 중 가장 최근 실행입니다."
              : "가장 최근 실행의 결과입니다."
            : "모델과 하네스 조합의 성능을 비교하세요."
        }
      >
        <a className="btn primary mobile" href="#/new">
          <Plus />새 실행
        </a>
      </Title>
      <Alert>{recent.error?.message}</Alert>
      {recent.isPending && <Loading />}
      {top ? (
        <>
          <Highlight key={top.id} run={top} />
          <Panel
            title={
              <>
                최근 실행 <span className="count">{recent.data?.total}</span>
              </>
            }
            meta={
              <a className="text-link" href="#/runs">
                전체 보기
                <ArrowRight size={15} />
              </a>
            }
          >
            <RunRows runs={recent.data?.runs ?? []} />
          </Panel>
        </>
      ) : (
        recent.data && (
          <Panel>
            <Empty
              action={
                <div className="row">
                  <a className="btn" href="#/targets">
                    타깃 확인
                  </a>
                  <a className="btn primary" href="#/new">
                    <Plus />새 실행
                  </a>
                </div>
              }
            >
              아직 실행 기록이 없습니다. Sanity 프리셋으로 시작해 보세요.
            </Empty>
          </Panel>
        )
      )}
    </>
  );
}

const pageSize = 15;
export function Runs({ params }: { params: URLSearchParams }) {
  const [editing, setEditing] = useState<EditTarget | null>(null);
  const [latest, setLatest] = useState(false);
  const [q, setQ] = useState(params.get("q") ?? "");
  const [status, setStatus] = useState<RunStatus | "">("");
  const [offset, setOffset] = useState(0);
  const search = useDebounce(q);
  const [favorite, setFavorite] = useState(params.get("favorite") === "true");
  const [tag, setTag] = useState(params.get("tag") ?? "");
  const family = params.get("family") ?? "";
  const query = {
    q: search,
    status,
    limit: pageSize,
    offset,
    favorite,
    tag: useDebounce(tag),
    family,
  };
  const runs = useRuns(query);
  const total = runs.data?.total ?? 0;
  function save(next: string, starred = favorite, filter = tag) {
    setQ(next);
    setFavorite(starred);
    setTag(filter);
    setOffset(0);
    window.history.replaceState(
      null,
      "",
      "#/runs?" + qs({ q: next, family, favorite: starred, tag: filter }),
    );
  }
  return (
    <>
      <Title
        title="실행 기록"
        sub="진행 상황을 확인하고 완료된 결과와 트레이스를 살펴보세요."
      >
        <button aria-expanded={latest} onClick={() => setLatest(!latest)}>
          최신 실측
        </button>
        <a className="btn" href="#/compare">
          실행 비교
        </a>
        <a href="#/new" className="btn primary">
          <Plus />새 실행
        </a>
      </Title>
      {latest && <LatestResults />}
      <Panel
        title={
          <>
            실행 <span className="count">{total}</span>
          </>
        }
        meta={
          <div className="row filters">
            <div className="search">
              <Search />
              <input
                type="search"
                maxLength={160}
                value={q}
                onChange={(e) => save(e.target.value)}
                placeholder="모델, 하네스, 버전, 날짜, 메모 검색"
                aria-label="실행 검색"
              />
            </div>
            <select
              aria-label="실행 상태"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value as RunStatus);
                setOffset(0);
              }}
            >
              <option value="">모든 상태</option>
              {(
                [
                  "running",
                  "queued",
                  "paused",
                  "completed",
                  "cancelled",
                  "failed",
                ] as RunStatus[]
              ).map((s) => (
                <option value={s} key={s}>
                  {statuses[s]}
                </option>
              ))}
            </select>
          </div>
        }
      >
        <div className="row filters run-filters">
          <label className="check">
            <input
              type="checkbox"
              checked={favorite}
              onChange={(e) => {
                save(q, e.target.checked);
              }}
            />
            즐겨찾기만
          </label>
          <input
            aria-label="태그 필터"
            placeholder="태그로 필터"
            value={tag}
            onChange={(e) => {
              save(q, favorite, e.target.value);
            }}
          />
          {family && (
            <a className="text-link" href="#/runs">
              관련 실행 필터 해제
            </a>
          )}
        </div>
        <small>
          모델, 하네스, 버전, 날짜(UTC), 태그, 메모를 검색합니다. 연필
          아이콘으로 기준 실행을 지정할 수 있습니다.
        </small>
        <Alert>{runs.error?.message}</Alert>
        {runs.isPending ? (
          <Loading />
        ) : runs.data?.runs.length ? (
          <RunRows manage={setEditing} runs={runs.data.runs} />
        ) : (
          <Empty>해당하는 실행이 없습니다.</Empty>
        )}
        {editing && <EditRun {...editing} close={() => setEditing(null)} />}
        {(offset > 0 || total > pageSize) && (
          <div className="row end pagination">
            <button
              disabled={!offset}
              onClick={() => setOffset(Math.max(0, offset - pageSize))}
            >
              <ChevronLeft /> 이전
            </button>
            {1 + Math.floor(offset / pageSize)} / {Math.ceil(total / pageSize)}
            <button
              disabled={offset + pageSize >= total}
              onClick={() => setOffset(offset + pageSize)}
            >
              다음
              <ChevronRight />
            </button>
          </div>
        )}
      </Panel>
    </>
  );
}
