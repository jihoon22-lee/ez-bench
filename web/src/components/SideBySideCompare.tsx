import { AdapterOptions } from "./AdapterOptions";
import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { TrialRecord } from "../types";
import {
  decimal,
  duration,
  shortDigest,
  versionLabels,
  warningLabels,
} from "../lib";
import { Alert, Harness, Loading, Modal, Status } from "./UI";

import { Patch, Timeline } from "./Trace";
const signalLabel: Record<string, string> = {
  context_limit: "컨텍스트 한도",
  request_format: "요청 형식",
  repeated_calls: "동일 호출 반복",
  edit_not_recovered: "편집 오류 후 성공 미관측",
  no_change: "파일 변경 없음",
  timeout: "시간 초과",
};
type Mode = "summary" | "diff" | "turns" | "verifier";
function Inspect({
  trial,
  mode,
  split,
}: {
  trial: TrialRecord;
  mode: Mode;
  split: boolean;
}) {
  const [attempt, setAttempt] = useState<number | undefined>();
  const query = useInfiniteQuery({
    queryKey: ["trace", trial.id, trial.attempt, trial.status, attempt],
    queryFn: ({ pageParam }) =>
      api.trace(trial.run_id, trial.id, pageParam, attempt),
    initialPageParam: 0,
    getNextPageParam: (page) => page.next_offset ?? undefined,
  });
  const page = query.data?.pages[0];
  if (query.error) return <Alert>{query.error.message}</Alert>;
  if (!page) return <Loading />;
  const { trial: t } = page;
  const events = query.data!.pages.flatMap((p) => p.events);
  const m = t.metrics;
  const d = t.diagnostics;
  const verifier =
    t.verifier_status === "invalid"
      ? "무효"
      : t.verifier_status === "valid"
        ? "유효"
        : t.verifier_status;
  const notices =
    d?.warning_codes.filter(
      (c) => c !== "compile_error" && c !== "verifier_invalid",
    ) ?? [];
  return (
    <div className="inspect stack">
      <div className="spread">
        <Harness kind={t.harness} />
        <Status value={t.status} />
      </div>
      <strong>
        {t.target_id} · {t.model}
      </strong>
      <div className="spread">
        <span>{t.repeat_index + 1}회차</span>
        {page.attempts.length > 1 ? (
          <select
            aria-label="시도 선택"
            value={attempt ?? trial.attempt}
            onChange={(e) => setAttempt(+e.target.value)}
          >
            {page.attempts.map((a) => (
              <option value={a} key={a}>
                시도 {a}
              </option>
            ))}
          </select>
        ) : (
          <small>시도 {t.attempt}</small>
        )}
      </div>
      {t.failure_category !== "none" && (
        <Alert tone={t.status === "infra_error" ? "warn" : "error"}>
          {t.failure_category}
          <br />
          {d?.verifier_error ? "채점 파일 누락" : t.failure_reason}
        </Alert>
      )}
      {d?.submission_issue && (
        <Alert tone="warn">
          <strong>제출 코드 · 컴파일 오류</strong>
          <div>{d.first_diagnostic}</div>
        </Alert>
      )}
      {!!d?.repeated_tool_name_errors && (
        <Alert tone="warn">
          이름이 중복된 도구 호출 오류 {d.repeated_tool_name_errors}건 · 턴
          타임라인에서 확인하세요.
        </Alert>
      )}
      {!!notices.length && (
        <Alert tone="warn">
          경고 · {warningLabels(notices, d?.input_tool)}
        </Alert>
      )}
      {!!t.warnings.length && (
        <details open={!d}>
          <summary>실행 메시지 ({t.warnings.length})</summary>
          <pre>{t.warnings.join("\n")}</pre>
        </details>
      )}
      {mode === "summary" && (
        <>
          <dl>
            <dt>에이전트 종료</dt>
            <dd>{d?.agent_termination ?? t.termination_reason}</dd>
            <dt>채점기</dt>
            <dd>
              {verifier} {d?.verifier_error}
            </dd>
            {d && (
              <>
                <dt>유효 점수</dt>
                <dd>{d.score ?? "—"}</dd>
                <dt>등록 버전</dt>
                <dd>{d.provider_version || "—"}</dd>
                <dt>실행 버전</dt>
                <dd>
                  {t.harness_version || "—"} · {versionLabels[d.version_status]}
                </dd>
                <dt>프록시 계측</dt>
                <dd>{d.proxy_complete ? "완전" : "불완전"}</dd>
                <dt>하네스 기록</dt>
                <dd>{d.harness_complete ? "완전" : "불완전"}</dd>
              </>
            )}
            <dt>계측</dt>
            <dd>
              {t.telemetry_status} · {m.usage_source}
            </dd>
            {d &&
              (d.harness_usage_samples != null ||
                d.proxy_usage_samples != null) && (
                <>
                  <dt>사용량 표본</dt>
                  <dd>
                    하네스 {d.harness_usage_samples ?? "—"} · 프록시{" "}
                    {d.proxy_usage_samples ?? "—"}
                  </dd>
                  <dt>위임 도구 호출</dt>
                  <dd>{d.delegation_calls ?? "—"}</dd>
                </>
              )}
            <dt>시간 / 한도</dt>
            <dd>
              {duration(m.duration_sec)} / {duration(t.effective_timeout_sec)}
            </dd>
            <dt>턴 · 완료</dt>
            <dd>
              {m.turns} · {m.completed_turns}
            </dd>
            <dt>토큰</dt>
            <dd>
              {decimal(
                m.total_tokens || m.usage_samples ? m.total_tokens : null,
              )}
            </dd>
            <dt>도구 오류 / 호출</dt>
            <dd>
              {m.tool_errors} / {m.tool_calls}
            </dd>
            <dt>편집 오류 / 호출</dt>
            <dd>
              {m.edit_errors} / {m.edit_calls}
            </dd>
          </dl>
          {d?.activity && (
            <details>
              <summary>도구별 동작과 오류 위치</summary>
              <dl>
                <dt>첫 도구 / 첫 편집 성공</dt>
                <dd>
                  {duration(d.activity.first_tool_sec)} /{" "}
                  {duration(d.activity.first_edit_sec)}
                </dd>
                <dt>동일 인수 재호출 / 편집 복구</dt>
                <dd>
                  {d.activity.repeated_calls} / {d.activity.edit_recoveries}
                </dd>
                <dt>최초 오류 / 마지막 도구 성공</dt>
                <dd>
                  {d.activity.first_error_event == null
                    ? "—"
                    : "#" + (d.activity.first_error_event + 1)}{" "}
                  /{" "}
                  {d.activity.last_success_event == null
                    ? "—"
                    : "#" + (d.activity.last_success_event + 1)}
                </dd>
                <dt>읽기 / 편집 / 검색 / 셸 / 기타</dt>
                <dd>
                  {["read", "edit", "search", "shell", "other"]
                    .map((k) => d.activity!.categories[k] ?? 0)
                    .join(" / ")}
                </dd>
                <dt>도구별 오류 / 호출</dt>
                <dd>
                  {Object.entries(d.activity.calls).map(([tool, n]) => (
                    <div key={tool}>
                      {tool} · 오류 {d.activity!.errors[tool] ?? 0} / {n}
                    </div>
                  ))}
                </dd>
              </dl>
              {d.activity.signals.map((code) => (
                <span className="tag" key={code}>
                  {signalLabel[code] ?? code}
                </span>
              ))}
            </details>
          )}
          <AdapterOptions
            snapshot={t.adapter_snapshot}
            status={t.adapter_status}
          />
          <details>
            <summary>상세 계측과 과제 정보</summary>
            <dl>
              <dt>데이터셋 · 버전</dt>
              <dd>
                {t.benchmark_id} · {t.dataset_version || "—"}
              </dd>
              <dt>체크섬</dt>
              <dd>{shortDigest(t.task_checksum)}</dd>
              {!d && (
                <>
                  <dt>실행 버전</dt>
                  <dd>{t.harness_version || "—"}</dd>
                </>
              )}
              <dt>네트워크</dt>
              <dd>{t.network_policy}</dd>
              <dt>준비 / 에이전트 / 채점</dt>
              <dd>
                {duration(m.setup_duration_sec)} /{" "}
                {duration(m.agent_duration_sec)} /{" "}
                {duration(m.verifier_duration_sec)}
              </dd>
              <dt>TTFT · tok/s</dt>
              <dd>
                {decimal(m.ttft_ms)} ms · {decimal(m.tokens_per_sec)}
              </dd>
              <dt>TTFT 표본 / 생성 요청</dt>
              <dd>
                {m.ttft_samples} / {m.measured_requests}
              </dd>
              <dt>입력 / 출력 / 추론</dt>
              <dd>
                {decimal(m.input_tokens)} / {decimal(m.output_tokens)} /{" "}
                {decimal(m.reasoning_tokens)}
              </dd>
              <dt>캐시 읽기 / 쓰기</dt>
              <dd>
                {decimal(m.cached_tokens)} / {decimal(m.cache_write_tokens)}
              </dd>
              <dt>하네스 세금</dt>
              <dd>
                {m.measured_requests
                  ? decimal(m.system_prompt_bytes / 1024) + " KB"
                  : "—"}
              </dd>
              <dt>HTTP / 재시도</dt>
              <dd>
                {m.http_requests} / {m.http_retries}
              </dd>
              <dt>429 / 5xx / 인증</dt>
              <dd>
                {m.http_429_count} / {m.http_5xx_count} /{" "}
                {m.http_auth_error_count}
              </dd>
              <dt>마지막 도구</dt>
              <dd>{t.last_tool || "—"}</dd>
            </dl>
          </details>
          <details open>
            <summary>마지막 출력</summary>
            <pre>{t.last_output || "저장된 출력이 없습니다."}</pre>
          </details>
        </>
      )}
      {mode === "diff" && (
        <Patch raw={t.diff_excerpt} status={t.diff_status} split={split} />
      )}
      {mode === "verifier" && (
        <>
          <strong>
            채점기 · {verifier} {d?.verifier_error}
          </strong>
          <small>채점 로그 끝부분</small>
          <pre>{t.verifier_output || "저장된 채점 결과가 없습니다."}</pre>
        </>
      )}
      {mode === "turns" && (
        <>
          <Timeline events={events} more={query.hasNextPage} />
          {query.hasNextPage && (
            <button
              disabled={query.isFetchingNextPage}
              onClick={() => void query.fetchNextPage()}
            >
              다음 이벤트
            </button>
          )}
        </>
      )}
    </div>
  );
}
export function SideBySideCompare({
  trials,
  close,
}: {
  trials: TrialRecord[];
  close: () => void;
}) {
  const [mode, setMode] = useState<Mode>("summary");
  const [split, setSplit] = useState(false);
  const [failure, setFailure] = useState("");
  const [rep, setRep] = useState(trials[0].repeat_index);
  const reps = [...new Set(trials.map((t) => t.repeat_index))].sort(
    (a, b) => a - b,
  );
  return (
    <Modal title={trials[0].task_id} wide close={close}>
      <div className="tabs detail-tabs">
        {(["summary", "diff", "turns", "verifier"] as Mode[]).map((m, i) => (
          <button key={m} aria-pressed={m === mode} onClick={() => setMode(m)}>
            {["결과 요약", "변경 Diff", "턴 타임라인", "채점 로그"][i]}
          </button>
        ))}
      </div>
      <div className="spread">
        <span className="sub">{trials[0].benchmark_id} · 타깃별 상세</span>
        {mode === "diff" && (
          <div className="segmented">
            <button onClick={() => setSplit(false)} aria-pressed={!split}>
              통합
            </button>
            <button onClick={() => setSplit(true)} aria-pressed={split}>
              분할
            </button>
          </div>
        )}
        {trials.length > 1 && (
          <select
            aria-label="비교 실패 유형"
            value={failure}
            onChange={(e) => setFailure(e.target.value)}
          >
            <option value="">전체 결과</option>
            {[
              ...new Set(
                trials
                  .filter((t) => t.repeat_index === rep)
                  .map((t) => t.failure_category),
              ),
            ].map((c) => (
              <option value={c} key={c}>
                {c === "none" ? "실패 분류 없음" : c}
              </option>
            ))}
          </select>
        )}
        {reps.length > 1 && (
          <select
            aria-label="반복 회차"
            value={rep}
            onChange={(e) => {
              setRep(+e.target.value);
              setFailure("");
            }}
          >
            {reps.map((r) => (
              <option value={r} key={r}>
                {r + 1}회차
              </option>
            ))}
          </select>
        )}
      </div>
      <div className="inspect-grid">
        {trials
          .filter(
            (t) =>
              t.repeat_index === rep &&
              (!failure || t.failure_category === failure),
          )
          .map((t) => (
            <Inspect mode={mode} split={split} trial={t} key={t.id} />
          ))}
      </div>
    </Modal>
  );
}
