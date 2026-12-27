import {
  useEffect,
  useId,
  useRef,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  AlertCircle,
  ArrowUpRight,
  Check,
  Clock3,
  Inbox,
  LoaderCircle,
  X,
} from "lucide-react";
import type {
  HarnessKind,
  RunRecord,
  RunStatus,
  TrialRecord,
  TrialStatus,
} from "../types";
import {
  decimal,
  duration,
  harnesses,
  hashRun,
  pct,
  ratio,
  stages,
  statuses,
  timer,
} from "../lib";

export function Alert({
  children,
  tone = "error",
}: {
  children: ReactNode;
  tone?: "error" | "warn" | "info" | "good";
}) {
  return children ? (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={"alert " + tone}
    >
      {tone === "good" ? <Check /> : <AlertCircle />}
      <div>{children}</div>
    </div>
  ) : null;
}
export function Empty({
  children,
  action,
}: {
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <Inbox size={26} />
      <span>{children}</span>
      {action}
    </div>
  );
}
export function Loading({ label = "불러오는 중" }: { label?: string }) {
  return (
    <p className="loading" role="status">
      <LoaderCircle className="spin" />
      {label}
    </p>
  );
}
export function Title({
  title,
  sub,
  children,
}: {
  title: ReactNode;
  sub?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="heading spread">
      <div className="shrink">
        <h1>{title}</h1>
        {sub && <div className="sub">{sub}</div>}
      </div>
      {children && <div className="row">{children}</div>}
    </div>
  );
}
export function Panel({
  title,
  meta,
  children,
  className = "",
}: {
  title?: ReactNode;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"panel " + className}>
      {(title || meta) && (
        <div className="panel-head spread">
          <h2>{title}</h2>
          {meta}
        </div>
      )}
      {children}
    </section>
  );
}
export function Status({ value }: { value: RunStatus | TrialStatus }) {
  return (
    <span className={"badge " + value}>
      <i className="dot" />
      {statuses[value]}
    </span>
  );
}
export function Harness({
  kind,
  iconOnly = false,
}: {
  kind: HarnessKind;
  iconOnly?: boolean;
}) {
  return (
    <span className="harness" title={harnesses[kind]}>
      <span className={"hmark " + kind} aria-hidden>
        {kind === "opencode"
          ? "○"
          : kind === "pi"
            ? "π"
            : kind === "omp"
              ? "Ω"
              : harnesses[kind].slice(0, 1)}
      </span>
      {!iconOnly && harnesses[kind]}
    </span>
  );
}
export function Metric({
  label,
  value,
  note,
  tone = "",
  icon,
}: {
  label: ReactNode;
  value: ReactNode;
  note?: ReactNode;
  tone?: string;
  icon?: ReactNode;
}) {
  return (
    <div className={"metric " + tone}>
      <div className="spread">
        <span>{label}</span>
        {icon}
      </div>
      <strong>{value}</strong>
      {note && <small>{note}</small>}
    </div>
  );
}
const clockListeners = new Set<() => void>();
let clockNow = Date.now();
let clockTimer: number | undefined;

function subscribeClock(listener: () => void) {
  clockListeners.add(listener);
  if (clockTimer === undefined) {
    clockNow = Date.now();
    clockTimer = window.setInterval(() => {
      clockNow = Date.now();
      for (const fn of clockListeners) fn();
    }, 1000);
  }
  return () => {
    clockListeners.delete(listener);
    if (clockListeners.size === 0 && clockTimer !== undefined) {
      window.clearInterval(clockTimer);
      clockTimer = undefined;
    }
  };
}

function getClockSnapshot() {
  return clockNow;
}

export function Elapsed({
  start,
  end,
}: {
  start?: string | null;
  end?: string | null;
}) {
  const active = Boolean(start && !end);
  const now = useSyncExternalStore(
    active ? subscribeClock : () => () => {},
    getClockSnapshot,
    getClockSnapshot,
  );
  return (
    <time className="mono">
      {start ? timer((end ? Date.parse(end) : now) - Date.parse(start)) : "—"}
    </time>
  );
}
export function Progress({ run }: { run: RunRecord }) {
  const fraction = ratio(run.completed_trials, run.total_trials);
  return (
    <div className="progress" title={pct(fraction)}>
      <span style={{ width: pct(fraction ?? 0) }} />
    </div>
  );
}
function StageInfo({ trial }: { trial: TrialRecord }) {
  const now = useSyncExternalStore(
    subscribeClock,
    getClockSnapshot,
    getClockSnapshot,
  );
  const start = trial.stage_started_at || trial.started_at;
  const seconds = start ? (now - Date.parse(start)) / 1000 : 0;
  const overdue =
    seconds > Math.max(300, (trial.effective_timeout_sec ?? 600) * 0.8);
  return (
    <span className={"stage" + (overdue ? " warn" : "")}>
      {stages[trial.stage] || "실행 중"}
      {overdue && <small>단계 유지 {duration(seconds)}</small>}
    </span>
  );
}
export function LiveTrials({ trials }: { trials: TrialRecord[] }) {
  const active = trials.filter((t) => t.status === "running");
  if (!active.length) return null;
  return (
    <Panel
      title={
        <>
          <span className="dot pulse" />
          진행 중인 트라이얼
        </>
      }
      meta={<span className="count">{active.length}</span>}
      className="live"
    >
      {active.map((t) => (
        <div className="live-row" key={t.id}>
          <Harness kind={t.harness} />
          <div className="shrink">
            <strong>{t.task_id}</strong>
            <small>
              {t.model} · {t.benchmark_id} · {t.repeat_index + 1}회차
            </small>
          </div>
          <StageInfo trial={t} />
          <div className="time">
            <Clock3 size={14} />
            <Elapsed start={t.started_at} />
            <small>에이전트 한도 {duration(t.effective_timeout_sec)}</small>
          </div>
        </div>
      ))}
    </Panel>
  );
}
export function Modal({
  title,
  children,
  close,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (!d.open) d.showModal();
    return () => {
      if (d.open) d.close();
    };
  }, []);
  return (
    <dialog
      className={wide ? "wide" : ""}
      ref={ref}
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <div className="dialog-inner">
        <div className="spread">
          <h2 id={titleId}>{title}</h2>
          <button className="icon" aria-label="닫기" onClick={close}>
            <X />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}
export function RunSummary({ run }: { run: RunRecord }) {
  return (
    <div className="metrics">
      <Metric
        label="트라이얼 진행률"
        value={pct(ratio(run.completed_trials, run.total_trials))}
        note={
          decimal(run.completed_trials) +
          " / " +
          decimal(run.total_trials) +
          "건"
        }
      />
      <Metric
        label="통과율"
        value={pct(
          ratio(run.passed_trials, run.passed_trials + run.failed_trials),
        )}
        tone="good"
        note={
          "평가 대상 " + decimal(run.passed_trials + run.failed_trials) + "건"
        }
      />
      <Metric
        label="통과 · 실패"
        value={
          <>
            {run.passed_trials} <span className="dim">/</span>{" "}
            <span className={run.failed_trials ? "bad" : ""}>
              {run.failed_trials}
            </span>
          </>
        }
        note={"인프라 오류 " + run.infra_error_trials + "건 별도"}
      />
      <Metric
        label="경과 시간"
        value={<Elapsed start={run.started_at} end={run.finished_at} />}
        note={run.target_ids.length + "개 타깃 · " + run.repeats + "회 반복"}
      />
    </div>
  );
}
export function RunLink({
  id,
  label = "상세 보기",
}: {
  id: string;
  label?: string;
}) {
  return (
    <a className="text-link" href={hashRun(id)}>
      {label}
      <ArrowUpRight size={15} />
    </a>
  );
}
