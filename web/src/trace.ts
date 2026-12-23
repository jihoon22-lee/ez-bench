export type LineKind = "add" | "del" | "context" | "file" | "hunk" | "note";
export interface DiffLine {
  kind: LineKind;
  text: string;
  before?: number;
  after?: number;
}
export interface Side {
  left?: DiffLine;
  right?: DiffLine;
  full?: DiffLine;
}

export function parsePatch(raw: string): DiffLine[] {
  const rows: DiffLine[] = [];
  let left = 0,
    right = 0,
    inHunk = false;
  const lines = raw.split(/\r?\n/);
  if (!lines.at(-1)) lines.pop();
  for (const text of lines) {
    const hunk = text.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      left = Number(hunk[1]);
      right = Number(hunk[2]);
      inHunk = true;
      rows.push({ kind: "hunk", text });
    } else if (
      text.startsWith("diff --git ") ||
      (!inHunk && /^(--- |\+\+\+ )/.test(text))
    ) {
      inHunk = false;
      rows.push({ kind: "file", text });
    } else if (inHunk && text.startsWith("-"))
      rows.push({ kind: "del", before: left++, text });
    else if (inHunk && text.startsWith("+"))
      rows.push({ kind: "add", after: right++, text });
    else if (inHunk && text.startsWith(" "))
      rows.push({ kind: "context", before: left++, after: right++, text });
    else rows.push({ kind: "note", text });
  }
  return rows;
}

export function sideRows(rows: DiffLine[]): Side[] {
  const result: Side[] = [];
  let minus: DiffLine[] = [],
    plus: DiffLine[] = [];
  const flush = () => {
    for (let i = 0; i < Math.max(minus.length, plus.length); i++)
      result.push({ left: minus[i], right: plus[i] });
    minus = [];
    plus = [];
  };
  for (const row of rows) {
    if (row.kind === "del") {
      if (plus.length) flush();
      minus.push(row);
    } else if (row.kind === "add") plus.push(row);
    else {
      flush();
      result.push(
        row.kind === "context" ? { left: row, right: row } : { full: row },
      );
    }
  }
  flush();
  return result;
}

export type TraceEvent = Record<string, unknown>;
export interface Turn {
  name: string;
  events: TraceEvent[];
  tools: string[];
  errors: number;
  partial: boolean;
}

export function isError(e: TraceEvent) {
  return (
    !!e.isError ||
    e.type === "error" ||
    e.type === "incomplete" ||
    !!e.error ||
    Number(e.status) >= 400 ||
    (e.type === "termination" && e.reason !== "completed")
  );
}
export function groupTurns(events: TraceEvent[]) {
  const groups = new Map<string, Turn>();
  let active = 0;
  for (const e of events) {
    const type = String(e.type);
    if (typeof e.turn === "number") active = e.turn;
    else if (["turn_start", "step_start"].includes(type)) active++;
    const name =
      type === "http"
        ? "HTTP 계측"
        : type === "termination" || type === "verifier"
          ? "종료와 채점"
          : active
            ? "턴 " + active
            : "준비";
    const turn: Turn = groups.get(name) ?? {
      name,
      events: [],
      tools: [],
      errors: 0,
      partial: false,
    };
    turn.events.push(e);
    if (isError(e)) turn.errors++;
    if (["tool_result", "tool_execution_end", "tool_use"].includes(type))
      turn.tools.push(String(e.tool ?? e.toolName ?? "도구"));
    if (type === "turn_start" || type === "step_start" || e.partial === true)
      turn.partial = true;
    if (type === "turn_end" || type === "step_finish") turn.partial = false;
    groups.set(name, turn);
  }
  return [...groups.values()];
}

export function eventDetail(e: TraceEvent) {
  if (e.type === "usage")
    return (
      "누적 입력 " +
      (e.input_tokens ?? "—") +
      " · 출력 " +
      (e.output_tokens ?? "—") +
      " · 캐시 " +
      (e.cached_tokens ?? "—")
    );
  if (e.type === "http")
    return [
      e.method,
      e.path,
      e.status,
      e.ttft_ms == null ? "" : "TTFT " + e.ttft_ms + " ms",
      e.duration_ms == null ? "" : e.duration_ms + " ms",
    ]
      .filter(Boolean)
      .join(" · ");
  return [e.reason, e.verifier, e.text, e.args, e.detail, e.error, e.message]
    .filter(Boolean)
    .map((v) => (typeof v === "string" ? v : JSON.stringify(v)))
    .join("\n");
}
