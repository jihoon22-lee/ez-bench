import type {
  HarnessKind,
  RunRecord,
  RunStatus,
  TargetSpec,
  TrialStatus,
} from "./types";
import { qs } from "./api";

export const statuses: Record<RunStatus | TrialStatus, string> = {
  queued: "대기",
  running: "실행 중",
  paused: "일시정지",
  completed: "완료",
  failed: "실패",
  cancelled: "취소",
  pending: "대기",
  passed: "통과",
  infra_error: "인프라",
  skipped: "건너뜀",
};
export const stages: Record<string, string> = {
  setup: "설정 확인",
  "environment-start": "환경 준비",
  "agent-start": "에이전트 실행",
  "agent-end": "출력 수집",
  "verification-start": "채점 중",
  simulation: "모의 실행",
};
export const harnesses: Record<HarnessKind, string> = {
  opencode: "OpenCode",
  pi: "Pi",
  omp: "OMP",
  codex: "Codex",
  claude: "Claude",
  custom: "Custom",
};
export const isOpen = (r?: RunRecord) =>
  !!r && ["running", "queued", "paused"].includes(r.status);
export const ratio = (a: number, b: number) => (b ? a / b : null);
export const decimal = (n?: number | null, d = 1) =>
  n == null || !Number.isFinite(n)
    ? "—"
    : Number(n.toFixed(d)).toLocaleString("en-US", {
        maximumFractionDigits: d,
      });
export const pct = (n?: number | null, d = 1) =>
  n == null ? "—" : decimal(n * 100, d) + "%";
export const duration = (seconds?: number | null) => {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const s = Math.max(0, Math.floor(seconds));
  if (s >= 3600)
    return Math.floor(s / 3600) + "시간 " + Math.floor((s % 3600) / 60) + "분";
  if (s >= 60) return Math.floor(s / 60) + "분 " + (s % 60) + "초";
  return decimal(Math.max(0, seconds)) + "초";
};
export const timer = (milliseconds: number) => {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return [
    Math.floor(seconds / 3600),
    Math.floor((seconds % 3600) / 60),
    seconds % 60,
  ]
    .map((n) => String(n).padStart(2, "0"))
    .join(":");
};
export const localTime = (date?: string | null, year = false) =>
  date
    ? new Intl.DateTimeFormat("sv-SE", {
        year: year ? "numeric" : undefined,
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
        .format(new Date(date))
        .replace("−", "-")
    : "—";
export const shortDigest = (d?: string | null) =>
  d?.replace(/^sha256:/, "").slice(0, 10) || "—";
export const list = (text: string) => [
  ...new Set(
    text
      .split(/[,\n]/)
      .map((x) => x.trim())
      .filter(Boolean),
  ),
];
export const toggle = <T>(values: T[], value: T) =>
  values.includes(value)
    ? values.filter((v) => v !== value)
    : [...values, value];
export const targetModels = (
  t: Pick<TargetSpec, "model" | "available_models">,
) => [
  ...new Set(
    [t.model, ...t.available_models].filter((m) => m && m !== "default"),
  ),
];
export const targetsBySource = (targets: TargetSpec[]) =>
  [...targets].sort(
    (a, b) =>
      Number(b.source === "yaml") - Number(a.source === "yaml") ||
      Number(b.linked) - Number(a.linked),
  );
export const hashRun = (id: string, tab = "") =>
  "#/runs/" + encodeURIComponent(id) + (tab ? "/" + tab : "");
export const launchUrl = (
  target?: string,
  model?: string,
  thinking?: string | null,
) => "#/new?" + qs({ target, model, thinking });

export function launchError(
  params: URLSearchParams,
  targets: Pick<
    TargetSpec,
    | "id"
    | "model"
    | "ez_code_provider_id"
    | "available_models"
    | "variants"
    | "catalog_state"
    | "linked"
  >[],
): string | null {
  if (params.has("source") || params.has("template")) {
    const value = params.get("source") ?? params.get("template") ?? "";
    return params.size === 1 &&
      !!value.trim() &&
      !/[\u0000-\u001f\u007f\ufffd]/.test(value)
      ? null
      : "원본 또는 템플릿 하나만 지정하세요.";
  }
  for (const [key, value] of params) {
    if (
      !["target", "model", "thinking", "benchmark"].includes(key) ||
      (key !== "benchmark" && params.getAll(key).length !== 1) ||
      !value.trim() ||
      /[\u0000-\u001f\u007f\ufffd]/.test(value)
    )
      return "중복되거나 올바르지 않은 실행 링크입니다.";
  }
  const id = params.get("target");
  const model = params.get("model");
  const strength = params.get("thinking");
  if (!id) return model || strength ? "실행 링크에 타깃이 없습니다." : null;
  const matches = targets.filter((t) => t.id === id);
  if (matches.length !== 1)
    return "실행 링크의 타깃을 하나로 확인할 수 없습니다.";
  const t = matches[0];
  const linked = id.startsWith("ezcode:") || !!t.ez_code_provider_id;
  if (
    (linked && !t.linked) ||
    ["unavailable", "error", "ambiguous"].includes(t.catalog_state ?? "")
  )
    return "실행 링크의 타깃에 연결할 수 없습니다.";
  if (
    id.startsWith("ezcode:") &&
    (id !== "ezcode:" + t.ez_code_provider_id || !model)
  )
    return "Provider와 모델을 모두 지정한 실행 링크가 필요합니다.";
  if (model && !(linked ? t.available_models : targetModels(t)).includes(model))
    return "실행 링크의 모델이 이 타깃에 등록되어 있지 않습니다.";
  if (
    strength &&
    (!model ||
      !Array.isArray(t.variants[model]) ||
      !t.variants[model].includes(strength))
  )
    return "실행 링크의 추론 강도를 이 모델에서 확인할 수 없습니다.";
  return null;
}
export const pages = {
  overview: "개요",
  runs: "실행 기록",
  compare: "실행 비교",
  new: "새 실행",
  targets: "타깃 관리",
  datasets: "데이터셋",
  usage: "실사용 통계",
};
export type Page = keyof typeof pages;
export function route(hash: string) {
  const [path, ...rest] = hash.replace(/^#\/?/, "").split("?");
  let query = rest.join("?");
  if (path === "new") {
    try {
      decodeURIComponent(query);
    } catch {
      query = "invalid=";
    }
  }
  const [page, id, tab] = path.split("/");
  return {
    page: Object.hasOwn(pages, page) ? (page as Page) : ("overview" as const),
    id,
    tab,
    params: new URLSearchParams(query),
  };
}

export const versionLabels = {
  match: "일치",
  mismatch: "불일치",
  unknown: "미확인",
};

const resultWarnings: Record<string, string> = {
  version_unknown: "버전 미확인",
  version_mismatch: "버전 불일치",
  verifier_invalid: "채점 무효",
  build_failed: "빌드 실패 · 원인 미상",
  compile_error: "컴파일 오류",
  nonzero_exit: "비정상 종료",
  input_required: "사용자 입력 필요",
  partial_metering: "프록시 계측 불완전",
  partial_harness: "하네스 기록 불완전",
  small_sample: "소표본 (5과제 미만)",
};

export function warningLabels(codes: string[], inputTool?: string | null) {
  return codes
    .map((code) =>
      code === "input_required" && inputTool === "Web Search"
        ? "Web Search 승인 필요"
        : (resultWarnings[code] ?? "기타 경고"),
    )
    .join(" · ");
}
