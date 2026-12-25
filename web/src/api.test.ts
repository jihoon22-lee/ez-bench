import { afterEach, describe, expect, it, vi } from "vitest";
import { api, qs, request, runPath } from "./api";

describe("api utilities and fetch resilience", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("serializes query params omitting empty values and repeating arrays", () => {
    expect(qs({ a: "1", b: "", c: null, d: undefined, tag: ["x", "y"] })).toBe(
      "a=1&tag=x&tag=y",
    );
    expect(runPath("run/1#a")).toBe("/runs/run%2F1%23a");
  });

  it("formats array validation details and string details from error responses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 422,
        json: async () => ({
          detail: [{ field: "body.name", message: "too short" }],
        }),
      }),
    );
    await expect(request("/runs")).rejects.toThrow("body.name · too short");

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({ detail: "already running" }),
      }),
    );
    await expect(request("/runs/r1/pause")).rejects.toThrow("already running");
  });

  it("aborts hung requests with a clear timeout error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(
        (_url: string, init?: RequestInit) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () =>
              reject(new DOMException("Aborted", "AbortError")),
            );
          }),
      ),
    );
    await expect(request("/health", { timeoutMs: 25 })).rejects.toThrow(
      "요청 시간이 초과되었습니다",
    );
  });

  it("builds compare-task requests with encoded benchmark and task IDs", async () => {
    const mockFetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ run_id: "r1", benchmark_id: "ez-sanity", task_id: "t1", entries: [] }),
    });
    vi.stubGlobal("fetch", mockFetch);
    await api.compareTask("r1", "ez-sanity", "task/1");
    expect(mockFetch).toHaveBeenCalledWith(
      "/api/runs/r1/compare-task?benchmark_id=ez-sanity&task_id=task%2F1",
      expect.objectContaining({ headers: expect.any(Object) }),
    );
  });
});
