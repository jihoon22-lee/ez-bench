import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import {
  decimal,
  hashRun,
  launchUrl,
  localTime,
  pct,
  versionLabels,
  warningLabels,
} from "../lib";
import type { LatestResult, Mapping, TargetSpec, UsageGroup } from "../types";
import { Alert, Empty, Panel } from "./UI";

const reasons: Record<string, string> = {
  unknown_model: "알 수 없는 모델",
  model_mismatch: "모델 불일치",
  thinking_mismatch: "추론 강도 불일치",
  target_missing: "매핑 대상 없음",
  unavailable: "타깃 연결 불가",
  unlinked: "현재 Provider 없음",
};

function Bench({ result: r }: { result: LatestResult }) {
  return (
    <div className="stack tight">
      <div className="spread">
        <a className="text-link" href={hashRun(r.run_id)}>
          {r.benchmark_id} · {r.dataset_version ?? "버전 미상"}
        </a>
        <strong>통과율 {pct(r.pass_rate)}</strong>
      </div>
      <small>
        {localTime(r.finished_at, true)} · {r.harness} · {r.profile} ·{" "}
        {r.thinking ?? "기본 강도"}
      </small>
      <small>
        등록 {r.provider_version ?? "—"} / 실행{" "}
        {r.harness_versions.join(", ") || "—"} ·{" "}
        {versionLabels[r.version_status]}
      </small>
      <dl>
        <dt>과제 × 반복</dt>
        <dd>
          {r.task_count} × {r.repeats}
        </dd>
        <dt>평가 / 인프라</dt>
        <dd>
          {r.evaluated_trials} / {r.infra_error_trials}
        </dd>
        <dt>생성 속도 (tok/s)</dt>
        <dd>{decimal(r.avg_tokens_per_sec)}</dd>
        <dt>평균 TTFT (ms)</dt>
        <dd>{decimal(r.avg_ttft_ms)}</dd>
        <dt>해결당 토큰</dt>
        <dd>{decimal(r.tokens_per_solved)}</dd>
      </dl>
      {r.warnings.length > 0 && (
        <Alert tone="warn">{warningLabels(r.warnings)}</Alert>
      )}
    </div>
  );
}

export function UsagePairs({ groups }: { groups: UsageGroup[] }) {
  return (
    <div className="stack">
      <h2>Provider × 모델별 사용량</h2>
      <small>
        실사용과 벤치는 수집 조건과 토큰 기준이 다릅니다. 같은 Provider ID와
        모델의 결과만 표시하며 수동 매핑은 이동에만 사용합니다.
      </small>
      {!groups.length && <Empty>선택한 조합의 사용량이 없습니다.</Empty>}
      {groups.map((g, i) => {
        const perf = g.performance;
        const link = g.launch;
        const measured = perf.genTokPerSec != null;
        return (
          <Panel
            key={g.key + i}
            title={<span className="shrink">{g.label || g.key}</span>}
            meta={
              link?.target_id ? (
                <a
                  className="btn"
                  href={launchUrl(link.target_id, link.model, link.thinking)}
                >
                  실행 설정
                </a>
              ) : (
                <span className="tag warn">
                  {reasons[link?.status ?? ""] ?? "연결 불가"}
                </span>
              )
            }
          >
            <div className="stack tight shrink">
              <small>
                Provider {g.providerId} · 모델 {g.modelId || "알 수 없는 모델"}
              </small>
              {link?.status === "mapped" && (
                <Alert tone="info">
                  수동 매핑 → {link.target_id} · 실행 설정 전용
                </Alert>
              )}
              <div className="form-row usage-pair">
                <div>
                  <h3>실사용</h3>
                  <dl>
                    <dt>세션 / 턴</dt>
                    <dd>
                      {decimal(g.sessions)} / {decimal(g.turns)}
                    </dd>
                    <dt>시간 계측 / 실시간 턴</dt>
                    <dd>
                      {decimal(perf.timedTurns)} / {decimal(perf.liveTurns)}
                    </dd>
                    <dt>생성 속도 (tok/s)</dt>
                    <dd>
                      {decimal(perf.genTokPerSec ?? perf.estTokPerSec)}{" "}
                      {measured
                        ? "실측"
                        : perf.estTokPerSec != null
                          ? "추정"
                          : ""}
                    </dd>
                    <dt>평균 TTFT (ms)</dt>
                    <dd>{decimal(perf.avgTtftMs)}</dd>
                    <dt>기간 총 토큰</dt>
                    <dd>{decimal(g.total)}</dd>
                    <dt>입력 / 출력</dt>
                    <dd>
                      {decimal(g.input)} / {decimal(g.output)}
                    </dd>
                  </dl>
                </div>
                <div className="stack tight">
                  <h3>최신 벤치 실측</h3>
                  {g.benchmarks?.length ? (
                    g.benchmarks.map((r, j) => (
                      <Bench key={r.run_id + j} result={r} />
                    ))
                  ) : (
                    <small>조건에 맞는 원본 실측이 없습니다.</small>
                  )}
                </div>
              </div>
            </div>
          </Panel>
        );
      })}
    </div>
  );
}

export function ProviderMappings({
  targets,
  rows,
  groups,
}: {
  targets: TargetSpec[];
  rows: Mapping[];
  groups: UsageGroup[];
}) {
  const [old, setOld] = useState("");
  const [target, setTarget] = useState("");
  const cache = useQueryClient();
  const save = useMutation({
    mutationFn: (item: Mapping) =>
      item.target_id
        ? api.addMapping(item)
        : api.removeMapping(item.provider_id),
    onSuccess: async (data) => {
      cache.setQueryData(["mappings"], data);
      setOld("");
      setTarget("");
      await cache.invalidateQueries({ queryKey: ["usage"] });
    },
  });
  const current = (id: string) => targets.some((t) => t.id === "ezcode:" + id);
  const available = targets.filter(
    (t) =>
      !["unavailable", "error", "ambiguous"].includes(t.catalog_state ?? ""),
  );
  const known = [
    ...new Set(
      groups
        .map((g) => g.providerId)
        .filter((s): s is string => !!s && !current(s)),
    ),
  ];
  return (
    <Panel>
      <details>
        <summary>과거 Provider 수동 매핑 ({rows.length})</summary>
        <div className="stack">
          <small>
            ez-bench 서버의 로컬 설정에만 저장합니다. 현재 Provider가 다시
            나타나면 원래 ID를 우선합니다. 사용량과 벤치 점수는 이전하지
            않습니다.
          </small>
          <form
            className="stack tight"
            onSubmit={(e) => {
              e.preventDefault();
              save.mutate({ provider_id: old, target_id: target });
            }}
          >
            <div className="form-row">
              <label>
                과거 Provider ID
                <input
                  required
                  list="historical-providers"
                  value={old}
                  onChange={(e) => setOld(e.target.value)}
                />
              </label>
              <datalist id="historical-providers">
                {known.map((p) => (
                  <option key={p} value={p} />
                ))}
              </datalist>
              <label>
                이동할 타깃
                <select
                  required
                  value={target}
                  onChange={(e) => setTarget(e.target.value)}
                >
                  <option value="">직접 선택</option>
                  {available.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} · {t.id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="row end">
              <button
                className="primary"
                disabled={!old || !target || save.isPending}
              >
                매핑 추가
              </button>
            </div>
          </form>
          <Alert>{save.error?.message}</Alert>
          {rows.map((r) => (
            <div className="spread" key={r.provider_id}>
              <span className="shrink">
                {r.provider_id} → {r.target_id}
                <small>
                  {current(r.provider_id)
                    ? "원래 Provider 우선"
                    : !available.some((t) => t.id === r.target_id)
                      ? "대상 없음 · 적용 안 됨"
                      : "실행 설정 전용"}
                </small>
              </span>
              <button
                disabled={save.isPending}
                aria-label={r.provider_id + " 매핑 해제"}
                onClick={() => save.mutate({ ...r, target_id: "" })}
              >
                매핑 해제
              </button>
            </div>
          ))}
        </div>
      </details>
    </Panel>
  );
}
