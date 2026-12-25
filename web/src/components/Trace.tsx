import { useMemo, useState } from "react";
import { AlertCircle, ChevronRight, Wrench } from "lucide-react";
import {
  eventDetail,
  groupTurns,
  isError,
  parsePatch,
  sideRows,
  type DiffLine,
  type TraceEvent,
} from "../trace";
import { Empty } from "./UI";

function Line({
  line,
  mode,
}: {
  line?: DiffLine;
  mode: "left" | "right" | "unified";
}) {
  if (!line) return <span className="diff-line blank" />;
  const label =
    mode === "left"
      ? line.before
      : mode === "right"
        ? line.after
        : (line.after ?? line.before);
  return (
    <span className={"diff-line " + line.kind}>
      {label != null && <b>{label}</b>}
      <code>{line.text || " "}</code>
    </span>
  );
}
export function Patch({
  raw,
  status,
  split,
}: {
  raw: string;
  status: string;
  split: boolean;
}) {
  const lines = useMemo(() => (raw ? parsePatch(raw) : []), [raw]);
  const counts = useMemo(
    () => ({
      add: lines.filter((l) => l.kind === "add").length,
      del: lines.filter((l) => l.kind === "del").length,
    }),
    [lines],
  );
  const splitRows = useMemo(
    () => (split ? sideRows(lines) : []),
    [split, lines],
  );
  if (!raw)
    return (
      <Empty>
        {["unchanged", "empty"].includes(status)
          ? "파일 변경이 없습니다."
          : "저장된 Diff가 없습니다."}
      </Empty>
    );
  return (
    <>
      <div className="row diff-total">
        <span className="good">+{counts.add}</span>
        <span className="bad">−{counts.del}</span>
        <small>{status}</small>
      </div>
      <div
        className="patch"
        tabIndex={0}
        role="region"
        aria-label="파일 변경 내용"
      >
        {!split ? (
          lines.map((l, i) => <Line key={i} line={l} mode="unified" />)
        ) : (
          <div className="split">
            <div className="diff-pair">
              <b>변경 전</b>
              <b>변경 후</b>
            </div>
            {splitRows.map((row, i) =>
              row.full ? (
                <Line key={i} line={row.full} mode="unified" />
              ) : (
                <div className="diff-pair" key={i}>
                  <Line line={row.left} mode="left" />
                  <Line line={row.right} mode="right" />
                </div>
              ),
            )}
          </div>
        )}
      </div>
    </>
  );
}
const labels: Record<string, string> = {
  turn_start: "시작",
  step_start: "시작",
  turn_end: "종료",
  text: "출력",
  tool_start: "도구 시작",
  tool_result: "도구 결과",
  error: "오류",
  usage: "사용량",
  diagnostic: "진단",
  verifier: "채점",
  http: "요청",
  termination: "종료 사유",
  incomplete: "중단된 이벤트",
};
export function Timeline({
  events,
  more,
}: {
  events: TraceEvent[];
  more: boolean;
}) {
  const [errors, setErrors] = useState(false);
  const [raw, setRaw] = useState(false);
  const groups = useMemo(() => groupTurns(events), [events]);
  const visible = useMemo(
    () => groups.filter((g) => !errors || g.errors),
    [groups, errors],
  );
  return (
    <>
      <div className="spread">
        <strong>턴 타임라인</strong>
        <small>
          {events.length}건{more ? " · 일부 로드됨" : ""}
        </small>
      </div>
      <div className="row">
        <label className="check">
          <input
            type="checkbox"
            checked={errors}
            onChange={() => setErrors(!errors)}
          />
          오류 포함
        </label>
        <label className="check">
          <input type="checkbox" checked={raw} onChange={() => setRaw(!raw)} />
          마스킹된 원문
        </label>
      </div>
      {!visible.length && (
        <Empty>
          {errors
            ? "불러온 이벤트에 오류가 없습니다."
            : "기록된 이벤트가 없습니다."}
        </Empty>
      )}
      {visible.map((group) => (
        <details
          key={group.name}
          className={"turn " + (group.errors ? "with-error" : "")}
        >
          <summary>
            <ChevronRight size={14} />
            <strong>{group.name}</strong>
            {group.tools.length > 0 && (
              <span>
                <Wrench size={13} /> {group.tools.length}
              </span>
            )}
            {group.partial && <span className="warn">미완료</span>}
            {group.errors > 0 && (
              <span className="bad">
                <AlertCircle size={14} /> {group.errors}
              </span>
            )}
            {group.tools.length > 0 && <small>{group.tools.join(" → ")}</small>}
          </summary>
          {group.events.map((e, i) => {
            const kind = String(e.type);
            const details = raw ? JSON.stringify(e, null, 2) : eventDetail(e);
            return (
              <div
                className={"trace-event " + (isError(e) ? "bad" : "")}
                key={i}
              >
                <strong>
                  {labels[kind] ?? kind}
                  {e.tool ? " · " + String(e.tool) : ""}
                </strong>
                {details && <pre>{details}</pre>}
              </div>
            );
          })}
        </details>
      ))}
    </>
  );
}
