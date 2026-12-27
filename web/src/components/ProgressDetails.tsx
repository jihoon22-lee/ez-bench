import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import { decimal, duration } from "../lib";
import type { RunRecord } from "../types";

export function ProgressDetails({ run }: { run: RunRecord }) {
  const query = useQuery({
    queryKey: ["run", run.id, "progress"],
    queryFn: () => api.progress(run.id),
    refetchInterval: 5000,
  });
  const p = query.data;
  if (!p) return <small>{query.error?.message || "진행 정보 확인 중"}</small>;
  const hours = run.started_at
    ? (Date.now() - Date.parse(run.started_at)) / 3600000
    : 0;
  const rate =
    hours > 0 && p.finished >= 3 && run.status === "running"
      ? p.finished / hours
      : null;
  const active = Object.values(p.inflight);
  const tokens = active
    .filter((a) => a.usage_samples > 0)
    .reduce((n, a) => n + a.total_tokens, 0);
  const remaining = rate
    ? (Math.max(0, run.total_trials - p.finished) * 3600) / rate
    : null;
  return (
    <div className="row sub" style={{ marginTop: 12 }}>
      <span>
        종료 표본 {p.usage_trials}/{p.finished} · {decimal(p.total_tokens, 0)}{" "}
        토큰
      </span>
      <span>재시도 {p.retries}회</span>
      {rate != null && remaining != null && (
        <span title="일시정지를 포함한 시작 이후 처리량 기준">
          {decimal(rate, 1)}건/시간 · 약 {duration(remaining)} 남음 ·{" "}
          {new Date(Date.now() + remaining * 1000).toLocaleString("ko-KR", {
            month: "numeric",
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
          })}{" "}
          예상
        </span>
      )}
      {!!active.length && (
        <span>
          진행 중 {active.reduce((n, a) => n + a.http_requests, 0)} 요청 ·{" "}
          {active.some((a) => a.usage_samples > 0) ? decimal(tokens, 0) : "—"}{" "}
          토큰
        </span>
      )}
    </div>
  );
}
