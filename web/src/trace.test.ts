import { describe, expect, it } from "vitest";
import { eventDetail, groupTurns, isError, parsePatch, sideRows } from "./trace";

describe("trace patch and timeline helpers", () => {
  it("parses unified diffs with accurate line numbers and side-by-side pairs", () => {
    const raw = [
      "diff --git a/calc.py b/calc.py",
      "--- a/calc.py",
      "+++ b/calc.py",
      "@@ -10,3 +10,4 @@",
      " def calc():",
      "-    return 1",
      "+    x = 2",
      "+    return x",
      " # end",
    ].join("\n");

    const lines = parsePatch(raw);
    expect(lines.filter((l) => l.kind === "file")).toHaveLength(3);
    expect(lines.filter((l) => l.kind === "hunk")).toHaveLength(1);
    const del = lines.find((l) => l.kind === "del");
    const adds = lines.filter((l) => l.kind === "add");
    expect(del?.before).toBe(11);
    expect(adds.map((a) => a.after)).toEqual([11, 12]);

    const paired = sideRows(lines);
    expect(paired.some((r) => r.left?.kind === "del" && r.right?.kind === "add")).toBe(true);
    expect(paired.some((r) => !r.left && r.right?.kind === "add")).toBe(true);
  });

  it("groups turns, tracks partial state and counts errors", () => {
    const events = [
      { type: "turn_start", turn: 1 },
      { type: "tool_result", turn: 1, tool: "edit", isError: true, detail: "not found" },
      { type: "turn_end", turn: 1 },
      { type: "turn_start", turn: 2 },
      { type: "text", turn: 2, text: "partial output", partial: true },
      { type: "http", method: "POST", path: "/v1/chat", status: 502, duration_ms: 42 },
      { type: "termination", reason: "agent_timeout", verifier: "valid" },
    ];
    const groups = groupTurns(events);
    expect(groups.map((g) => g.name)).toEqual(["턴 1", "턴 2", "HTTP 계측", "종료와 채점"]);
    expect(groups[0]).toMatchObject({ tools: ["edit"], errors: 1, partial: false });
    expect(groups[1].partial).toBe(true);
    expect(groups[2].errors).toBe(1);
    expect(groups[3].errors).toBe(1);
  });

  it("detects error events and formats details for usage, http, and generic events", () => {
    expect(isError({ type: "http", status: 200 })).toBe(false);
    expect(isError({ type: "http", status: 429 })).toBe(true);
    expect(isError({ type: "termination", reason: "completed" })).toBe(false);
    expect(isError({ type: "termination", reason: "nonzero_exit" })).toBe(true);
    expect(
      eventDetail({ type: "usage", input_tokens: 100, output_tokens: 20, cached_tokens: 5 }),
    ).toBe("누적 입력 100 · 출력 20 · 캐시 5");
    expect(
      eventDetail({ type: "http", method: "POST", path: "/v1", status: 200, ttft_ms: 120, duration_ms: 340 }),
    ).toBe("POST · /v1 · 200 · TTFT 120 ms · 340 ms");
  });
});
