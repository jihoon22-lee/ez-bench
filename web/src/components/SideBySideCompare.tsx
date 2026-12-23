import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { TrialRecord } from "../types";
import { decimal, duration, shortDigest } from "../lib";
import { Alert, Empty, Harness, Loading, Modal, Status } from "./UI";

function Inspect({ trial }: { trial: TrialRecord }) {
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
          {t.failure_reason}
        </Alert>
      )}
      <Alert tone="warn">{t.warnings.join("\n")}</Alert>
      <dl>
        <dt>에이전트 종료</dt>
        <dd>{t.termination_reason}</dd>
        <dt>채점기</dt>
        <dd>{t.verifier_status}</dd>
        <dt>계측</dt>
        <dd>
          {t.telemetry_status} · {m.usage_source}
        </dd>
        <dt>시간 / 한도</dt>
        <dd>
          {duration(m.duration_sec)} / {duration(t.effective_timeout_sec)}
        </dd>
        <dt>턴 · 완료</dt>
        <dd>
          {m.turns} · {m.completed_turns}
        </dd>
        <dt>토큰</dt>
        <dd>{decimal(m.total_tokens)}</dd>
        <dt>도구 오류 / 호출</dt>
        <dd>
          {m.tool_errors} / {m.tool_calls}
        </dd>
        <dt>편집 오류 / 호출</dt>
        <dd>
          {m.edit_errors} / {m.edit_calls}
        </dd>
      </dl>
      <details>
        <summary>상세 계측과 과제 정보</summary>
        <dl>
          <dt>데이터셋 · 버전</dt>
          <dd>
            {t.benchmark_id} · {t.dataset_version || "—"}
          </dd>
          <dt>체크섬</dt>
          <dd>{shortDigest(t.task_checksum)}</dd>
          <dt>하네스</dt>
          <dd>{t.harness_version || "—"}</dd>
          <dt>네트워크</dt>
          <dd>{t.network_policy}</dd>
          <dt>준비 / 에이전트 / 채점</dt>
          <dd>
            {duration(m.setup_duration_sec)} / {duration(m.agent_duration_sec)}{" "}
            / {duration(m.verifier_duration_sec)}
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
            {m.http_429_count} / {m.http_5xx_count} / {m.http_auth_error_count}
          </dd>
          <dt>마지막 도구</dt>
          <dd>{t.last_tool || "—"}</dd>
        </dl>
      </details>
      <details open>
        <summary>마지막 출력</summary>
        <pre>{t.last_output || "저장된 출력이 없습니다."}</pre>
      </details>
      <details open>
        <summary>변경 Diff · {t.diff_status}</summary>
        <pre>{t.diff_excerpt || "표시할 변경 내역이 없습니다."}</pre>
      </details>
      <details>
        <summary>채점기 출력</summary>
        <pre>{t.verifier_output || "저장된 채점 결과가 없습니다."}</pre>
      </details>
      <details>
        <summary>트레이스 · {events.length}건</summary>
        {events.length ? (
          <pre>{events.map((e) => JSON.stringify(e)).join("\n")}</pre>
        ) : (
          <Empty>저장된 트레이스가 없습니다.</Empty>
        )}
        {query.hasNextPage && (
          <button
            disabled={query.isFetchingNextPage}
            onClick={() => void query.fetchNextPage()}
          >
            다음 이벤트
          </button>
        )}
      </details>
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
  const [rep, setRep] = useState(trials[0].repeat_index);
  const reps = [...new Set(trials.map((t) => t.repeat_index))].sort(
    (a, b) => a - b,
  );
  return (
    <Modal title={trials[0].task_id} wide close={close}>
      <div className="spread">
        <span className="sub">{trials[0].benchmark_id} · 타깃별 상세</span>
        {reps.length > 1 && (
          <select
            aria-label="반복 회차"
            value={rep}
            onChange={(e) => setRep(+e.target.value)}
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
          .filter((t) => t.repeat_index === rep)
          .map((t) => (
            <Inspect trial={t} key={t.id} />
          ))}
      </div>
    </Modal>
  );
}
