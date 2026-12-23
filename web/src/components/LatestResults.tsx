import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import {
  decimal,
  hashRun,
  localTime,
  pct,
  versionLabels,
  warningLabels,
} from "../lib";
import { Alert, Harness, Loading, Panel } from "./UI";
import type { LatestResult } from "../types";

function Result({ row: r }: { row: LatestResult }) {
  const finished = r.evaluated_trials + r.infra_error_trials;
  return (
    <Panel
      title={
        <>
          <Harness kind={r.harness} /> {r.model}
        </>
      }
      meta={
        <a className="text-link" href={hashRun(r.run_id)}>
          실행 열기
        </a>
      }
    >
      <div className="stack tight shrink">
        <small>
          {r.provider_id ?? "독립"} ·{" "}
          {r.provider_version
            ? "등록 " + r.provider_version
            : "실행 " + (r.harness_versions.join(", ") || "미확인")}{" "}
          · {r.thinking ?? "기본 강도"} · {r.profile} ·{" "}
          {localTime(r.finished_at, true)}
        </small>
        <div className="spread">
          <strong>
            {r.benchmark_id} · {r.dataset_version ?? "버전 미상"}
          </strong>
          <strong>통과율 {pct(r.pass_rate)}</strong>
        </div>
        <span>
          {r.task_count}과제 × {r.repeats}회 · 통과 {r.passed_trials} / 평가{" "}
          {r.evaluated_trials} · 인프라 {r.infra_error_trials}
        </span>
        {!!r.warnings.length && (
          <Alert tone="warn">경고 · {warningLabels(r.warnings)}</Alert>
        )}
        <details>
          <summary>조건과 계측</summary>
          <dl>
            <dt>등록 / 실행</dt>
            <dd>
              {r.provider_version ?? "—"} /{" "}
              {r.harness_versions.join(", ") || "—"} ·{" "}
              {versionLabels[r.version_status]}
            </dd>
            <dt>시간 제한</dt>
            <dd>
              {{
                task_default: "과제 기본값",
                hard_cap: "최대 시간 제한",
                multiplier: "배수 적용",
              }[r.timeout_policy] ?? "미확인"}
            </dd>
            <dt>모델 고정</dt>
            <dd>{r.pin_single_model ? "사용" : "해제"}</dd>
            <dt>계측 정책</dt>
            <dd>{r.strict_metering ? "엄격" : "부분 허용"}</dd>
            <dt>Wilson 95%</dt>
            <dd>
              {r.wilson_low == null || r.wilson_high == null
                ? "—"
                : pct(r.wilson_low) + " ~ " + pct(r.wilson_high)}
            </dd>
            <dt>평균 시간(초)</dt>
            <dd>{decimal(r.avg_duration_sec)}</dd>
            <dt>TTFT(ms) / tok/s</dt>
            <dd>
              {decimal(r.avg_ttft_ms)} / {decimal(r.avg_tokens_per_sec)}
            </dd>
            <dt>해결당 토큰</dt>
            <dd>{decimal(r.tokens_per_solved)}</dd>
            <dt>도구 / 편집 오류율</dt>
            <dd>
              {pct(r.tool_error_rate)} / {pct(r.edit_error_rate)}
            </dd>
            <dt>완전 계측 / 평가</dt>
            <dd>
              {r.complete_trials} / {r.evaluated_trials}
            </dd>
            <dt>프록시 완전 / 종료</dt>
            <dd>
              {r.proxy_complete_trials} / {finished}
            </dd>
            <dt>하네스 완전 / 종료</dt>
            <dd>
              {r.harness_complete_trials} / {finished}
            </dd>
            <dt>종료 사유</dt>
            <dd>
              {Object.entries(r.termination_counts)
                .map(
                  ([key, n]) =>
                    (({
                      completed: "정상 종료",
                      nonzero_exit: "비정상 종료",
                      unknown: "미확인",
                      agent_timeout: "시간 초과",
                      cancelled: "취소",
                      runtime_error: "실행 오류",
                      configuration_error: "설정 오류",
                    })[key] ?? "기타") +
                    " " +
                    n,
                )
                .join(" · ")}
            </dd>
          </dl>
        </details>
      </div>
    </Panel>
  );
}

export function LatestResults() {
  const [filters, setFilters] = useState<Record<string, string>>({
    profile: "stock",
  });
  const query = useQuery({
    queryKey: ["latest-results", filters],
    queryFn: () => api.latest(filters),
    gcTime: 0,
    retry: false,
  });
  return (
    <Panel title="조합별 최신 실측">
      <div className="stack latest-search">
        <small>
          완료한 Harbor 원본만 조회합니다. 추론 강도를 비우면 기본 강도만
          찾습니다. 평가 건수가 없으면 통과율은 — 로 표시합니다.
        </small>
        <form
          className="stack tight"
          onSubmit={(e) => {
            e.preventDefault();
            const next = Object.fromEntries(
              new FormData(e.currentTarget),
            ) as Record<string, string>;
            setFilters(next);
            if (JSON.stringify(next) === JSON.stringify(filters))
              void query.refetch();
          }}
        >
          <div className="latest-filters">
            <label>
              Provider ID
              <input name="provider_id" placeholder="전체" />
            </label>
            <label>
              하네스
              <select name="harness">
                <option value="">전체</option>
                <option>opencode</option>
                <option>pi</option>
                <option>omp</option>
              </select>
            </label>
            <label>
              모델 ID
              <input name="model" placeholder="전체" />
            </label>
            <label>
              추론 강도
              <input name="thinking" placeholder="네이티브 기본" />
            </label>
            <label>
              프로필
              <select name="profile">
                <option>stock</option>
                <option>user</option>
              </select>
            </label>
            <label>
              벤치마크 ID
              <input name="benchmark_id" placeholder="전체" />
            </label>
          </div>
          <div className="row end">
            <button className="primary" disabled={query.isFetching}>
              결과 조회
            </button>
          </div>
        </form>
        {query.isFetching && <Loading />}
        <Alert>{query.error?.message}</Alert>
        {query.data?.results.length === 0 && (
          <p role="status">조건에 맞는 실측이 없습니다.</p>
        )}
        <div className="latest-cards">
          {query.data?.results.map((r) => (
            <Result
              key={JSON.stringify([
                r.run_id,
                r.provider_id,
                r.harness,
                r.model,
                r.benchmark_id,
                r.dataset_version,
                r.provider_version,
                r.harness_versions,
              ])}
              row={r}
            />
          ))}
        </div>
      </div>
    </Panel>
  );
}
