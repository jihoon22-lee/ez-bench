import type { AdapterSnapshot, TrialRecord } from "../types";

export function AdapterOptions({
  snapshot: s,
  status,
}: {
  snapshot: AdapterSnapshot | null;
  status?: TrialRecord["adapter_status"];
}) {
  if (!s) return <small>어댑터 기록 없음</small>;
  const changed = status === "changed";
  return (
    <details className="adapter-options">
      <summary>
        어댑터 v{s.version} · 기본 옵션
        {status && (
          <span className={changed ? "warn" : ""}>
            {" "}
            ·{" "}
            {
              {
                match: "계획 일치",
                changed: "계획과 다름",
                unrecorded: "계획 기록 없음",
              }[status]
            }
          </span>
        )}
      </summary>
      <small>
        {s.profile} · 모델 고정 {s.pin_single_model ? "요청" : "해제"} ·{" "}
        {s.proxy ? "프록시 계측" : "직접 연결"} ·{" "}
        {s.offline ? "폐쇄망" : "과제 네트워크"}
      </small>
      <pre>{s.options.join(" ")}</pre>
      {s.has_extra_args && (
        <small className="warn">
          추가 인수 사용 · 기본 옵션만으로 전체 실행을 재현할 수 없습니다.
        </small>
      )}
    </details>
  );
}
