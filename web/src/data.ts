import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, runPath } from "./api";
import type { RunQuery, RunEventItem, RunRecord } from "./types";

export function useDebounce<T>(value: T, delay = 300) {
  const [out, set] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => set(value), delay);
    return () => clearTimeout(id);
  }, [value, delay]);
  return out;
}
export const useCatalog = () =>
  useQuery({
    queryKey: ["targets"],
    queryFn: () => api.targets(),
    refetchInterval: 60000,
  });
export const useBenchmarks = () =>
  useQuery({ queryKey: ["benchmarks"], queryFn: api.benchmarks });
export const useRuns = (query: RunQuery = {}) =>
  useQuery({
    queryKey: ["runs", query],
    queryFn: () => api.runs(query),
    refetchInterval: 15000,
  });
export const useMatrix = (id: string, scope?: string) =>
  useQuery({
    queryKey: ["run", id, "matrix", scope],
    queryFn: () => api.matrix(id, scope),
    enabled: !!id,
  });
export const useTrials = (id: string, enabled = true) =>
  useQuery({
    queryKey: ["run", id, "trials", "live"],
    queryFn: () => api.trials(id, { status: "running" }),
    enabled: !!id && enabled,
  });

const kinds = [
  "run_created",
  "run_started",
  "run_completed",
  "run_cancelled",
  "run_paused",
  "run_resumed",
  "run_failed",
  "run_retry",
  "trial_started",
  "trial_finished",
  "trial_backoff",
  "target_paused",
  "trial_stage",
];

export function parseSseEvent(raw: string): RunEventItem | null {
  try {
    const parsed = JSON.parse(raw);
    if (
      parsed &&
      typeof parsed === "object" &&
      typeof parsed.seq === "number" &&
      typeof parsed.kind === "string"
    ) {
      return parsed as RunEventItem;
    }
    return null;
  } catch {
    return null;
  }
}

export function useFeed(id: string, live: boolean) {
  const cache = useQueryClient();
  const history = useQuery({
    queryKey: ["history", id],
    queryFn: () => api.history(id),
    enabled: !!id,
    staleTime: 0,
  });
  const ready = history.isFetchedAfterMount || history.isError;
  const [connected, set] = useState(false);
  useEffect(() => {
    if (!live || !ready || !id) return;
    const key = ["history", id];
    const cursor =
      cache.getQueryData<{ events: RunEventItem[] }>(key)?.events.at(-1)?.seq ??
      0;
    const source = new EventSource(
      "/api" + runPath(id) + "/events?after_seq=" + cursor,
    );
    let timer: number | undefined;
    const pending = {
      summary: false,
      trials: false,
      matrix: false,
      runs: false,
    };

    function flush() {
      timer = undefined;
      if (pending.summary)
        void cache.invalidateQueries({ queryKey: ["run", id, "summary"] });
      if (pending.trials)
        void cache.invalidateQueries({ queryKey: ["run", id, "trials"] });
      if (pending.matrix)
        void cache.invalidateQueries({ queryKey: ["run", id, "matrix"] });
      if (pending.runs) void cache.invalidateQueries({ queryKey: ["runs"] });
      pending.summary = pending.trials = pending.matrix = pending.runs = false;
    }

    function schedule(delayMs: number) {
      timer ??= window.setTimeout(flush, delayMs);
    }

    function update(event: MessageEvent<string>) {
      const item = parseSseEvent(event.data);
      if (!item) return;
      cache.setQueryData(key, (old?: { events: RunEventItem[] }) => ({
        events: [
          ...(old?.events ?? []).filter((e) => e.seq < item.seq),
          item,
        ].slice(-50),
      }));
      if (item.kind === "trial_stage" || item.kind === "trial_started") {
        pending.trials = true;
        schedule(1000);
        return;
      }
      if (item.kind === "trial_finished") {
        const completed = item.payload?.completed_trials;
        const total = item.payload?.total_trials;
        if (typeof completed === "number" && typeof total === "number") {
          cache.setQueryData<{ run: RunRecord }>(
            ["run", id, "summary"],
            (old) =>
              old
                ? {
                    run: {
                      ...old.run,
                      completed_trials: completed,
                      total_trials: total,
                    },
                  }
                : old,
          );
        }
        pending.summary = true;
        pending.trials = true;
        pending.matrix = true;
        schedule(1200);
        return;
      }
      pending.summary = pending.trials = pending.matrix = pending.runs = true;
      schedule(450);
    }

    for (const kind of kinds)
      source.addEventListener(kind, update as EventListener);
    source.onopen = () => set(true);
    source.onerror = () => set(false);
    const fallback = window.setInterval(() => {
      if (source.readyState !== EventSource.OPEN) {
        pending.summary = pending.trials = pending.runs = true;
        flush();
      }
    }, 5000);
    return () => {
      window.clearInterval(fallback);
      window.clearTimeout(timer);
      source.close();
      set(false);
    };
  }, [id, live, ready, cache]);
  return { connected, events: history.data?.events || [] };
}
