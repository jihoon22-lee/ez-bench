import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, runPath } from "./api";
import type { RunQuery, RunEventItem } from "./types";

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
    queryKey: ["run", id, "trials"],
    queryFn: () => api.trials(id),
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
  "trial_stage",
];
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
    function refresh() {
      timer = undefined;
      void cache.invalidateQueries({ queryKey: ["run", id] });
      void cache.invalidateQueries({ queryKey: ["runs"] });
    }
    function update(event: MessageEvent<string>) {
      const item: RunEventItem = JSON.parse(event.data);
      cache.setQueryData(key, (old?: { events: RunEventItem[] }) => ({
        events: [
          ...(old?.events ?? []).filter((e) => e.seq < item.seq),
          item,
        ].slice(-50),
      }));
      timer ??= window.setTimeout(refresh, 420);
    }
    for (const kind of kinds)
      source.addEventListener(kind, update as EventListener);
    source.onopen = () => set(true);
    source.onerror = () => set(false);
    const fallback = window.setInterval(() => {
      if (source.readyState !== EventSource.OPEN) refresh();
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
