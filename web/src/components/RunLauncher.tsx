import { AdapterOptions } from "./AdapterOptions";
import { useId, useState } from "react";
import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowRight,
  CircleCheck,
  Layers,
  Play,
  Plus,
  RefreshCw,
  X,
} from "lucide-react";
import { api } from "../api";
import { useBenchmarks, useCatalog, useDebounce } from "../data";
import {
  decimal,
  duration,
  hashRun,
  launchError,
  list,
  shortDigest,
  targetModels,
  targetsBySource,
  toggle,
} from "../lib";
import type {
  GuardrailConfig,
  RunPreview,
  RunRecipe,
  TargetSpec,
} from "../types";
import { Alert, Empty, Harness, Loading, Modal, Panel, Title } from "./UI";

type Choice = { models: string[]; strength: string };
const defaultChoice = (t: TargetSpec, model?: string | null): Choice => ({
  models: [model || targetModels(t)[0] || ""],
  strength: t.thinking_level ?? "",
});
function ModelChoice({
  target: t,
  value,
  update,
}: {
  target: TargetSpec;
  value: Choice;
  update: (choice: Choice) => void;
}) {
  const [custom, setCustom] = useState("");
  const models = targetModels(t);
  const id = useId();
  const strengths = value.models.map((m) => t.variants[m]).filter(Boolean);
  const allowed = strengths[0]?.filter((option) =>
    strengths.every((choices) => choices.includes(option)),
  );
  const setModels = (models: string[]) => update({ models, strength: "" });
  const add = (model: string) => {
    if (model.trim()) {
      setModels([...new Set([...value.models.filter(Boolean), model.trim()])]);
      setCustom("");
    }
  };
  return (
    <div className="model-choice stack">
      <div className="row">
        {value.models.filter(Boolean).map((model) => (
          <button
            className="chip"
            key={model}
            onClick={() => setModels(value.models.filter((m) => m !== model))}
            title="모델 제외"
          >
            {model}
            <X size={13} />
          </button>
        ))}
      </div>
      <div className="form-row">
        <label>
          모델 추가
          <select
            value=""
            aria-label={t.name + " 모델 선택"}
            onChange={(e) => add(e.target.value)}
          >
            <option value="">감지된 모델 {models.length}개</option>
            {models.map((m) => (
              <option key={m} disabled={value.models.includes(m)}>
                {m}
              </option>
            ))}
          </select>
        </label>
        <label>
          추론 강도
          <input
            list={id}
            value={value.strength}
            placeholder="예: low, high"
            onChange={(e) => update({ ...value, strength: e.target.value })}
          />
        </label>
        <datalist id={id}>
          {(allowed ?? ["minimal", "low", "medium", "high", "xhigh"]).map(
            (s) => (
              <option key={s}>{s}</option>
            ),
          )}
        </datalist>
      </div>
      <small>
        여러 추론 강도는 쉼표로 구분합니다. 기본 강도는 default입니다.
      </small>
      {t.catalog_state !== "ready" && (
        <div className="row nowrap">
          <input
            aria-label="모델 직접 입력"
            value={custom}
            placeholder="provider/model"
            onChange={(e) => setCustom(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") add(custom);
            }}
          />
          <button disabled={!custom.trim()} onClick={() => add(custom)}>
            <Plus />
            추가
          </button>
        </div>
      )}
      {!value.models.some(Boolean) && (
        <small className="warn">
          모델을 선택하세요. 모의 실행은 기본 모델로 진행할 수 있습니다.
        </small>
      )}
    </div>
  );
}

function Preview({ plan, refresh }: { plan: RunPreview; refresh: () => void }) {
  return (
    <>
      <div className="plan-total">
        <strong>{decimal(plan.total_trials)}</strong> 트라이얼
      </div>
      <p className="sub">
        {plan.tasks.length}개 과제 × {plan.targets.length}개 타깃 ×{" "}
        {plan.repeats}회
      </p>
      <dl>
        <dt>예상 소요 시간</dt>
        <dd>
          {plan.estimated_duration_sec == null
            ? "표본 부족"
            : duration(plan.estimated_duration_sec)}
        </dd>
        <dt>예상 토큰</dt>
        <dd>
          {plan.estimated_tokens == null
            ? "표본 부족"
            : decimal(plan.estimated_tokens, 0)}
        </dd>
        <dt>전체 동시 실행 상한</dt>
        <dd>{plan.host_slots}건</dd>
        <dt>에이전트 한도 합계</dt>
        <dd>{duration(plan.agent_budget_sec)}</dd>
      </dl>
      <small>
        같은 타깃·하네스·모델·추론 강도·벤치마크·프로필·실행 방식의 최근 완료
        표본이 각각 3건 이상일 때 동시성을 반영해 추정합니다. 합산 한도는 환경
        준비와 채점 시간을 제외합니다.
      </small>
      <div className="stack plan-targets">
        {plan.targets.map((t) => (
          <div className="stack tight" key={t.id}>
            <div className="spread">
              <Harness kind={t.harness} />
              <small>동시 {t.concurrency}건</small>
            </div>
            <strong>{t.model}</strong>
            <small>
              {t.thinking_level || "기본 강도"} ·{" "}
              {t.provider_version || "버전 미상"} ·{" "}
              {shortDigest(t.binary_digest)}
            </small>
            {t.adapter_snapshot && (
              <AdapterOptions snapshot={t.adapter_snapshot} />
            )}
          </div>
        ))}
      </div>
      <details>
        <summary>과제별 시간과 네트워크</summary>
        <div className="scroll preflight">
          {plan.tasks.map((t) => (
            <div key={t.benchmark_id + "/" + t.task_id}>
              <strong>{t.task_id}</strong>
              <small>
                {t.benchmark_id} · {t.task_timeout_sec}초 →{" "}
                {t.effective_timeout_sec}초
              </small>
              <small>
                실행 {t.network_policy} · 채점 {t.verifier_network_policy}
              </small>
            </div>
          ))}
        </div>
      </details>
      <Alert tone="warn">{plan.warnings.join("\n")}</Alert>
      <Alert>{plan.blockers.slice(0, 5).join("\n")}</Alert>
      <button className="quiet" onClick={refresh}>
        <RefreshCw />
        미리보기 갱신
      </button>
    </>
  );
}

export function RunLauncher({ params }: { params: URLSearchParams }) {
  const source = params.get("source");
  const template = params.get("template");
  const settings = useQuery({
    queryKey: ["recipe", source, template],
    queryFn: () => (source ? api.recipe(source) : api.template(template!)),
    enabled: !!(source || template),
    retry: false,
  });
  const catalog = useCatalog();
  const local = useQuery({
    queryKey: ["targets", "independent"],
    queryFn: () => api.targets(false, true),
    enabled: !catalog.data,
  });
  const available =
    catalog.data?.targets ??
    local.data?.targets.filter((t) => !t.ez_code_provider_id) ??
    [];
  const targets = targetsBySource(
    available.filter((t) => t.catalog_state !== "unavailable"),
  );
  if (
    !catalog.data &&
    catalog.isPending &&
    (!targets.length ||
      (params.has("target") &&
        !targets.some((t) => t.id === params.get("target"))))
  )
    return <Loading />;
  if (settings.error) return <Alert>{settings.error.message}</Alert>;
  if ((source || template) && !settings.data) return <Loading />;
  if (
    settings.data &&
    !settings.data.target_ids.every((id) => targets.some((t) => t.id === id))
  ) {
    if (catalog.isPending) return <Loading />;
    return (
      <Panel title="실행 설정 확인">
        <Alert>
          원래 타깃을 찾을 수 없습니다. 타깃 등록 상태를 확인하세요.
        </Alert>
        <a href="#/targets">타깃 관리</a>
      </Panel>
    );
  }
  const invalid = launchError(params, available);
  if (invalid)
    return (
      <Panel title="실행 설정 확인">
        <Alert>{invalid}</Alert>
        <div className="row">
          <a className="btn" href="#/targets">
            타깃 관리
          </a>
          <a className="btn" href="#/new">
            직접 선택
          </a>
        </div>
      </Panel>
    );
  if (!targets.length)
    return (
      <Panel>
        <Empty
          action={
            <a href="#/targets" className="btn primary">
              타깃 등록
              <ArrowRight />
            </a>
          }
        >
          모델을 실행할 타깃을 먼저 등록하세요.
        </Empty>
      </Panel>
    );
  return <Launcher targets={targets} params={params} initial={settings.data} />;
}

function Launcher({
  targets,
  params,
  initial,
}: {
  initial?: RunRecipe;
  targets: TargetSpec[];
  params: URLSearchParams;
}) {
  const [choices, setChoices] = useState<Record<string, Choice>>(() => {
    if (initial)
      return Object.fromEntries(
        initial.target_ids.map((id) => [
          id,
          {
            models: initial.model_overrides[id]?.length
              ? initial.model_overrides[id]
              : [targets.find((t) => t.id === id)?.model || ""],
            strength:
              initial.thinking_levels[id]?.join(", ") ||
              initial.thinking_overrides[id] ||
              initial.thinking_level ||
              "",
          },
        ]),
      );
    const t = targets.find((t) => t.id === params.get("target"));
    if (!t) return {};
    const choice = defaultChoice(t, params.get("model"));
    choice.strength = params.get("thinking") ?? choice.strength;
    return { [t.id]: choice };
  });
  const guard = initial?.guardrails;
  const [name, setName] = useState(initial?.name ?? "");
  const [templateName, setTemplateName] = useState(
    params.get("template") ?? "",
  );
  const templates = useQuery({
    queryKey: ["templates"],
    queryFn: api.templates,
  });
  const [pinned, setPinned] = useState(!!initial?.source_run_id);
  const [preset, setPreset] = useState(
    initial?.preset ?? (params.get("benchmark") ? "custom" : "sanity"),
  );
  const [bids, setBids] = useState(
    initial?.benchmarks ?? params.getAll("benchmark"),
  );
  const [seed, setSeed] = useState(initial?.seed ?? 42);
  const [environmentNotes, setEnvironmentNotes] = useState(
    initial?.environment_notes ?? "",
  );
  const [repeats, setRepeats] = useState(initial?.repeats ?? 1);
  const [limit, setLimit] = useState(
    String(initial?.max_tasks_per_benchmark ?? ""),
  );
  const [ids, setIds] = useState(initial?.task_ids.join(", ") ?? "");
  const [profile, setProfile] = useState(initial?.profile_mode ?? "stock");
  const [pin, setPin] = useState(initial?.pin_single_model ?? true);
  const [offline, setOffline] = useState(
    guard?.block_container_internet ?? false,
  );
  const [sim, setSim] = useState(initial?.execution_mode === "mock");
  const [meter, setMeter] = useState(
    guard?.strict_metering
      ? "strict"
      : guard?.use_metering_proxy === false
        ? "off"
        : "warn",
  );
  const [concurrency, setConcurrency] = useState(
    guard?.default_concurrency ?? 2,
  );
  const [retries, setRetries] = useState(guard?.max_infra_retries ?? 3);
  const [policy, setPolicy] = useState<GuardrailConfig["timeout_policy"]>(
    guard?.timeout_policy ?? "task_default",
  );
  const [seconds, setSeconds] = useState(guard?.task_timeout_sec ?? 600);
  const [multiplier, setMultiplier] = useState(guard?.timeout_multiplier ?? 1);
  const [confirm, setConfirm] = useState(false);
  const [allModel, setAllModel] = useState("");
  const cache = useQueryClient();
  const presets = useQuery({ queryKey: ["presets"], queryFn: api.presets });
  const benchmarks = useBenchmarks();
  const spec = presets.data?.presets.find((p) => p.id === preset);
  const datasets = preset === "custom" ? bids : (spec?.benchmarks ?? []);
  const taskIds = useQueries({
    queries: datasets.map((id) => ({
      queryKey: ["tasks", id],
      queryFn: () => api.tasks(id),
    })),
  });
  const selected = Object.keys(choices);
  const shared = targets
    .filter((t) => selected.includes(t.id))
    .map(targetModels);
  const common =
    shared[0]?.filter((m) => shared.every((c) => c.includes(m))) ?? [];
  const ready =
    selected.length > 0 &&
    datasets.length > 0 &&
    (sim || Object.values(choices).every((c) => c.models.some(Boolean)));
  const payload = {
    target_ids: selected,
    model_overrides: Object.fromEntries(
      Object.entries(choices).map(([id, c]) => [id, c.models.filter(Boolean)]),
    ),
    source_run_id: pinned ? initial?.source_run_id : null,
    thinking_levels: Object.fromEntries(
      Object.entries(choices)
        .filter(([, c]) => c.strength)
        .map(([id, c]) => [id, list(c.strength)]),
    ),
    profile_mode: profile,
    pin_single_model: pin,
    execution_mode: sim ? "mock" : "harbor_offline",
    preset,
    benchmarks: preset === "custom" ? bids : [],
    task_ids: list(ids),
    max_tasks_per_benchmark: limit ? Number(limit) : null,
    repeats,
    seed,
    environment_notes: environmentNotes,
    guardrails: {
      ...guard,
      timeout_policy: policy,
      task_timeout_sec: seconds,
      timeout_multiplier: multiplier,
      default_concurrency: concurrency,
      max_infra_retries: retries,
      block_container_internet: offline,
      use_metering_proxy: meter !== "off",
      strict_metering: meter === "strict",
    },
  };
  const updateTemplate = useMutation({
    mutationFn: (remove: boolean) =>
      remove
        ? api.deleteTemplate(templateName)
        : api.saveTemplate(templateName, { ...payload, name }),
    onSuccess: (_, remove) => {
      void cache.invalidateQueries({ queryKey: ["templates"] });
      if (!remove) void cache.invalidateQueries({ queryKey: ["recipe"] });
      if (remove) setTemplateName("");
    },
  });
  const serialized = JSON.stringify(payload);
  const stable = useDebounce(serialized, 400);
  const current = stable === serialized;
  const preview = useQuery({
    queryKey: ["preview", stable],
    queryFn: ({ signal }) => api.preview(JSON.parse(stable), signal),
    enabled: ready && current,
    retry: false,
  });
  const plan = ready && current ? preview.data : undefined;
  const start = useMutation({
    mutationFn: () =>
      api.create({ ...payload, name, preview_digest: plan?.preview_digest }),
    onSuccess: ({ run }) => {
      void cache.invalidateQueries({ queryKey: ["runs"] });
      window.location.hash = hashRun(run.id);
    },
  });
  const registered = targets.filter((t) => t.source === "yaml");
  const set = (t: TargetSpec, choice?: Choice) => {
    const next = { ...choices };
    if (choice) next[t.id] = choice;
    else delete next[t.id];
    setChoices(next);
    setAllModel("");
  };
  return (
    <>
      <Title
        title="새 실행"
        sub="모델과 하네스를 고른 뒤 실행 규모와 예상 시간을 확인하세요."
      />
      <details className="panel" open={!!params.get("template")}>
        <summary>실험 템플릿 · {templates.data?.names.length ?? 0}개</summary>
        <div className="row">
          {templates.data?.names.map((n) => (
            <a
              key={n}
              className="btn"
              href={"#/new?template=" + encodeURIComponent(n)}
            >
              {n}
            </a>
          ))}
        </div>
        <div className="row">
          <label>
            템플릿 이름
            <input
              value={templateName}
              maxLength={80}
              onChange={(e) => {
                setTemplateName(e.target.value);
                updateTemplate.reset();
              }}
            />
          </label>
          <button
            disabled={
              !templateName.trim() || !ready || updateTemplate.isPending
            }
            onClick={() => updateTemplate.mutate(false)}
          >
            {templates.data?.names.includes(templateName)
              ? "템플릿 덮어쓰기"
              : "템플릿 저장"}
          </button>
          {templates.data?.names.includes(templateName) && (
            <button
              disabled={updateTemplate.isPending}
              onClick={() => {
                if (window.confirm("이 템플릿을 삭제할까요?"))
                  updateTemplate.mutate(true);
              }}
            >
              템플릿 삭제
            </button>
          )}
          {updateTemplate.isSuccess && (
            <small role="status">
              {updateTemplate.variables ? "삭제됨" : "저장됨"}
            </small>
          )}
        </div>
        <Alert>{(templates.error || updateTemplate.error)?.message}</Alert>
      </details>
      {initial?.source_run_id && (
        <Panel title="실행 복제">
          <label className="check">
            <input
              type="checkbox"
              checked={pinned}
              onChange={(e) => {
                setPinned(e.target.checked);
                setLimit("");
              }}
            />
            원본 {initial.source_run_id}의 과제와 순서 고정
          </label>
          <small>고정하면 원본에 포함된 과제만 선택할 수 있습니다.</small>
        </Panel>
      )}
      <div className="launch-grid">
        <div className="stack">
          <Panel title="실행 설정">
            <div className="stack">
              <label>
                실행 이름
                <input
                  value={name}
                  maxLength={160}
                  placeholder="비워두면 실행 설정으로 이름을 만듭니다"
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
              <div className="form-row">
                <label>
                  실행 방식
                  <select
                    aria-label="실행 방식"
                    value={sim ? "mock" : "harbor"}
                    onChange={(e) => setSim(e.target.value === "mock")}
                  >
                    <option value="harbor">
                      Harbor · Docker에서 실모델 실행
                    </option>
                    <option value="mock">모의 실행 · 모델 호출 없음</option>
                  </select>
                </label>
                <label>
                  프로필
                  <select
                    value={profile}
                    onChange={(e) => setProfile(e.target.value)}
                  >
                    <option value="stock">순정 · stock</option>
                    <option value="user">실사용 스냅샷 · user</option>
                  </select>
                </label>
              </div>
              {profile === "user" && (
                <Alert tone="warn">
                  사용자 설정과 선택된 스킬·플러그인을 임시 복사합니다. 순정
                  실행과 비교할 때 프로필 차이가 포함됩니다.
                </Alert>
              )}
            </div>
          </Panel>
          <Panel
            title={
              <>
                타깃 선택 <span className="count">{selected.length}</span>
              </>
            }
            meta={
              <div className="row">
                {!!registered.length && (
                  <button
                    className="quiet"
                    onClick={() =>
                      setChoices(
                        Object.fromEntries(
                          registered.map((t) => [t.id, defaultChoice(t)]),
                        ),
                      )
                    }
                  >
                    등록 타깃 전체
                  </button>
                )}
                <button
                  className="quiet"
                  disabled={!selected.length}
                  onClick={() => setChoices({})}
                >
                  선택 해제
                </button>
              </div>
            }
          >
            {common.length > 0 && selected.length > 1 && (
              <div className="row nowrap shared-model">
                <select
                  aria-label="공통 모델"
                  value={allModel}
                  onChange={(e) => setAllModel(e.target.value)}
                >
                  <option value="">공통 모델 선택</option>
                  {common.map((m) => (
                    <option key={m}>{m}</option>
                  ))}
                </select>
                <button
                  disabled={!common.includes(allModel)}
                  onClick={() =>
                    setChoices(
                      Object.fromEntries(
                        selected.map((id) => [
                          id,
                          { models: [allModel], strength: "" },
                        ]),
                      ),
                    )
                  }
                >
                  일괄 적용
                </button>
              </div>
            )}
            <div className="stack tight">
              {targets.map((t) => (
                <div
                  className={"pick " + (choices[t.id] ? "selected" : "")}
                  key={t.id}
                >
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={!!choices[t.id]}
                      onChange={(e) =>
                        set(t, e.target.checked ? defaultChoice(t) : undefined)
                      }
                    />
                    <Harness kind={t.harness} iconOnly />
                    <span className="grow">
                      {t.name}
                      <small>
                        {t.source === "yaml"
                          ? "등록됨"
                          : t.source === "cli"
                            ? "로컬 CLI"
                            : "ez-code"}{" "}
                        · {t.id}
                      </small>
                    </span>
                    <span className="dim">
                      {t.available_models.length}개 모델
                    </span>
                  </label>
                  {choices[t.id] && (
                    <ModelChoice
                      target={t}
                      value={choices[t.id]}
                      update={(v) => set(t, v)}
                    />
                  )}
                </div>
              ))}
            </div>
          </Panel>
          <Panel title="벤치마크와 과제">
            <Alert>{(benchmarks.error || presets.error)?.message}</Alert>
            <div className="stack">
              <div className="form-row">
                <label>
                  프리셋
                  <select
                    aria-label="프리셋"
                    disabled={pinned}
                    value={preset}
                    onChange={(e) => {
                      setPreset(e.target.value);
                      setRepeats(
                        presets.data?.presets.find(
                          (p) => p.id === e.target.value,
                        )?.repeats ?? 1,
                      );
                      setIds("");
                      setLimit("");
                    }}
                  >
                    {presets.data?.presets.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  반복 횟수
                  <input
                    type="number"
                    value={repeats}
                    min={1}
                    max={10}
                    onChange={(e) => setRepeats(Number(e.target.value))}
                  />
                </label>
              </div>
              <p className="sub">{spec?.description}</p>
              {preset === "custom" ? (
                <div className="form-row">
                  {benchmarks.data?.benchmarks.map((b) => (
                    <label className="check" key={b.id}>
                      <input
                        type="checkbox"
                        checked={bids.includes(b.id)}
                        onChange={() => {
                          setBids(toggle(bids, b.id));
                          setIds("");
                        }}
                      />
                      {b.name} <small>{b.cached_task_count}건 캐시</small>
                    </label>
                  ))}
                </div>
              ) : (
                <div className="row">
                  {datasets.map((id) => (
                    <span className="tag" key={id}>
                      {id} · {spec?.tasks_per_benchmark[id] ?? "전체"}
                    </span>
                  ))}
                </div>
              )}
              <div className="form-row">
                <label>
                  벤치마크별 최대 과제 수
                  <input
                    type="number"
                    min={1}
                    value={limit}
                    disabled={pinned}
                    placeholder="프리셋 기본값"
                    onChange={(e) => setLimit(e.target.value)}
                  />
                </label>
                <label>
                  캐시에서 과제 추가
                  <select
                    value=""
                    onChange={(e) =>
                      setIds(toggle(list(ids), e.target.value).join(", "))
                    }
                  >
                    <option value="">과제 선택</option>
                    {taskIds.map((q, i) => (
                      <optgroup label={datasets[i]} key={datasets[i]}>
                        {q.data?.tasks.map((task) => (
                          <option value={task} key={task}>
                            {list(ids).includes(task) ? "✓ " : ""}
                            {task}
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
              </div>
              <label>
                과제 ID
                <textarea
                  value={ids}
                  rows={2}
                  placeholder="쉼표 또는 줄바꿈으로 구분합니다"
                  onChange={(e) => setIds(e.target.value)}
                />
                <small>직접 고르면 프리셋의 표본 수를 대체합니다.</small>
              </label>
            </div>
          </Panel>
          <Panel title="실행 한도와 계측">
            <div className="form-row">
              <label>
                샘플링 시드
                <input
                  type="number"
                  min={0}
                  max={2147483647}
                  value={seed}
                  disabled={pinned}
                  onChange={(e) => setSeed(Number(e.target.value))}
                />
              </label>
              <label>
                실험 환경 메모
                <input
                  value={environmentNotes}
                  maxLength={1000}
                  placeholder="서빙 엔진, 양자화, GPU 등"
                  onChange={(e) => setEnvironmentNotes(e.target.value)}
                />
              </label>
            </div>
            <div className="stack">
              <div className="form-row">
                <label>
                  타임아웃 정책
                  <select
                    value={policy}
                    onChange={(e) => setPolicy(e.target.value as typeof policy)}
                  >
                    <option value="task_default">과제 기본값</option>
                    <option value="multiplier">기본값에 배수 적용</option>
                    <option value="hard_cap">최대 시간 제한</option>
                  </select>
                </label>
                {policy === "hard_cap" && (
                  <label>
                    시간 상한 (초)
                    <input
                      type="number"
                      min={1}
                      max={86400}
                      value={seconds}
                      onChange={(e) => setSeconds(+e.target.value)}
                    />
                  </label>
                )}
                {policy === "multiplier" && (
                  <label>
                    배수
                    <input
                      type="number"
                      min={0.01}
                      max={100}
                      step={0.1}
                      value={multiplier}
                      onChange={(e) => setMultiplier(+e.target.value)}
                    />
                  </label>
                )}
                <label>
                  계측 정책
                  <select
                    value={meter}
                    onChange={(e) => setMeter(e.target.value)}
                  >
                    <option value="warn">부분 계측 허용 · 경고</option>
                    <option value="strict">
                      엄격 계측 · 미달 시 효율 비교 제외
                    </option>
                    <option value="off" disabled={offline}>
                      프록시 끄기
                    </option>
                  </select>
                </label>
                <label>
                  타깃당 최대 동시 실행
                  <input
                    type="number"
                    min={1}
                    max={32}
                    value={concurrency}
                    onChange={(e) => setConcurrency(+e.target.value)}
                  />
                </label>
                <label>
                  429·5xx 자동 재시도
                  <input
                    type="number"
                    min={0}
                    max={10}
                    value={retries}
                    onChange={(e) => setRetries(+e.target.value)}
                  />
                </label>
              </div>
              <label className="check">
                <input
                  type="checkbox"
                  checked={pin}
                  onChange={(e) => setPin(e.target.checked)}
                />
                단일 모델 고정 · 보조 역할에도 선택 모델 적용
              </label>
              <label className="check">
                <input
                  type="checkbox"
                  checked={offline}
                  onChange={(e) => {
                    setOffline(e.target.checked);
                    if (meter === "off") setMeter("warn");
                  }}
                />
                폐쇄망 · 컨테이너 외부 네트워크 차단
              </label>
              <small>
                같은 데이터 경로에서 최대 4개를 실행합니다. 프록시는 동일 서버의
                요청 간격 및 관측 사용량을 반영합니다. 턴·토큰은 관측 기준이며
                실행 중단 한도가 아닙니다.
              </small>
            </div>
          </Panel>
        </div>
        <Panel
          title={
            <>
              <Layers />
              실행 미리보기
            </>
          }
          className="preview"
        >
          {!ready ? (
            <Empty>타깃과 모델, 벤치마크를 선택하세요.</Empty>
          ) : !current || preview.isFetching ? (
            <Loading label="실행 조건 확인 중" />
          ) : preview.error ? (
            <>
              <Alert>{preview.error.message}</Alert>
              <a className="text-link" href="#/datasets">
                데이터셋 확인
                <ArrowRight />
              </a>
            </>
          ) : (
            plan && (
              <Preview plan={plan} refresh={() => void preview.refetch()} />
            )
          )}
          {sim ? (
            <Alert tone="info">
              모의 결과는 성능 비교에 사용할 수 없습니다.
            </Alert>
          ) : (
            <small>실행을 시작하면 모델 사용료가 발생할 수 있습니다.</small>
          )}
          <button
            className="primary"
            disabled={
              !plan?.ready ||
              preview.isFetching ||
              !!preview.error ||
              start.isPending
            }
            onClick={() => {
              start.reset();
              if (sim) start.mutate();
              else setConfirm(true);
            }}
          >
            <Play />
            {sim ? "모의 실행 시작" : "실행 확인"}
          </button>
          {!confirm && <Alert>{start.error?.message}</Alert>}
        </Panel>
      </div>
      {confirm && plan && (
        <Modal
          title="실모델 실행 확인"
          close={() => {
            if (!start.isPending) setConfirm(false);
          }}
        >
          <p>
            {plan.targets.length}개 타깃, 총 {plan.total_trials}개 트라이얼을
            시작합니다. 모델 사용료가 발생할 수 있습니다.
          </p>
          <div className="scroll">
            {plan.targets.map((t) => (
              <p className="row" key={t.id}>
                <CircleCheck size={16} />
                {t.name} · {t.model}
              </p>
            ))}
          </div>
          <Alert>{start.error?.message}</Alert>
          <div className="row end">
            <button
              disabled={start.isPending}
              onClick={() => setConfirm(false)}
            >
              돌아가기
            </button>
            <button
              className="primary"
              disabled={start.isPending}
              onClick={() => start.mutate()}
            >
              실모델 실행 시작
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
