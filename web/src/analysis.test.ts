import { describe, expect, it } from "vitest";
import { initialRuns } from "./components/CompareRuns";
import type { RunRecord } from "./types";
import {
  eventDetail,
  groupTurns,
  isError,
  parsePatch,
  sideRows,
} from "./trace";

describe("비교", () => {
  it("원본과 재분석본은 별도 표본으로 자동 선택하지 않는다", () => {
    const items = [
      { id: "analysis", reanalysis_of: "a", benchmarks: ["code"] },
      { id: "a", benchmarks: ["code"] },
      { id: "other", benchmarks: ["different"] },
      { id: "b", benchmarks: ["code"] },
    ].map((r) => ({ ...r, status: "completed" })) as RunRecord[];
    expect(initialRuns(items)).toEqual(["analysis", "b"]);
    expect(initialRuns([])).toEqual([]);
  });
  it("이전 버전과 행 수가 달라도 분할 Diff의 줄 번호를 보존한다", () => {
    const rows = parsePatch(
      "--- a/a\n+++ b/a\n@@ -4,3 +6,2 @@\n unchanged\n-old\n--- another line\n+new\n",
    );
    expect(rows.map((r) => r.kind)).toEqual([
      "file",
      "file",
      "hunk",
      "context",
      "del",
      "del",
      "add",
    ]);
    const paired = sideRows(rows);
    expect(paired[4].left?.before).toBe(5);
    expect(paired[4].right?.after).toBe(7);
    expect(paired[5].right).toBeUndefined();
  });
  it("하네스 턴, 오류, HTTP와 채점을 분리한다", () => {
    const turns = groupTurns([
      { type: "turn_start", turn: 1 },
      { type: "tool_result", tool: "read", turn: 1, isError: true },
      { type: "turn_end", turn: 1 },
      { type: "turn_start", turn: 2 },
      { type: "http", status: 429 },
      { type: "termination", reason: "agent_timeout" },
    ]);
    expect(turns.map((t) => t.name)).toEqual([
      "턴 1",
      "턴 2",
      "HTTP 계측",
      "종료와 채점",
    ]);
    expect(turns[0]).toMatchObject({
      errors: 1,
      tools: ["read"],
      partial: false,
    });
    expect(turns[1].partial).toBe(true);
    expect(turns[2].errors).toBe(1);
    expect(isError({ type: "http", status: 200 })).toBe(false);
    expect(eventDetail({ type: "usage", input_tokens: 0 })).toContain("입력 0");
  });
});
