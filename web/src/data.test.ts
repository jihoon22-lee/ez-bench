import { describe, expect, it } from "vitest";
import { parseSseEvent } from "./data";
import { ErrorBoundary } from "./components/ErrorBoundary";

describe("SSE parsing and ErrorBoundary resilience", () => {
  it("parses valid SSE event payloads and rejects malformed frames safely", () => {
    expect(
      parseSseEvent(
        JSON.stringify({
          seq: 12,
          run_id: "run-1",
          kind: "trial_finished",
          message: "done",
          payload: { completed_trials: 3, total_trials: 10 },
          created_at: "2026-01-01T00:00:00Z",
        }),
      ),
    ).toMatchObject({ seq: 12, kind: "trial_finished" });

    expect(parseSseEvent("{truncated")).toBeNull();
    expect(parseSseEvent("null")).toBeNull();
    expect(parseSseEvent(JSON.stringify({ kind: "missing_seq" }))).toBeNull();
  });

  it("derives error state and resets cleanly in ErrorBoundary", () => {
    const err = new Error("render boom");
    expect(ErrorBoundary.getDerivedStateFromError(err)).toEqual({ error: err });
    const instance = new ErrorBoundary({ children: null, scope: "page" });
    instance.state = { error: err };
    let nextState: unknown;
    instance.setState = ((s: unknown) => {
      nextState = s;
    }) as typeof instance.setState;
    instance.reset();
    expect(nextState).toEqual({ error: null });
  });
});
