import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  CircleCheck,
  CircleDashed,
  Link2,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import { useCatalog } from "../data";
import { harnesses, launchUrl, targetModels, targetsBySource } from "../lib";
import type { HarnessKind, TargetSpec } from "../types";
import { Alert, Harness, Loading, Modal, Panel, Title } from "./UI";

const provider = (t: TargetSpec) => t.source.startsWith("ez_code");
const safeId = (s: string) =>
  s
    .toLowerCase()
    .replace(/[^a-z0-9.-]+/g, "-")
    .replace(/^-+|-+$/g, "");
export const freeIds = (targets: TargetSpec[]) => [
  ...new Set(
    targets
      .filter((t) => t.harness === "opencode")
      .flatMap(targetModels)
      .filter((m) => /^opencode\/.+[-:]free$/i.test(m)),
  ),
];

interface Editor {
  base?: TargetSpec;
  model?: string;
  remove?: boolean;
}
function TargetEditor({
  editor,
  targets,
  close,
}: {
  editor: Editor;
  targets: TargetSpec[];
  close: () => void;
}) {
  const { base, remove } = editor;
  const cache = useQueryClient();
  const editing = base?.source === "yaml";
  const choices = targets.filter(provider);
  const [template, setTemplate] = useState(
    base?.ez_code_provider_id
      ? "ezcode"
      : base?.base_url
        ? "endpoint"
        : "native",
  );
  const [kind, setKind] = useState<HarnessKind>(base?.harness ?? "opencode");
  const [pid, setPid] = useState(
    base?.ez_code_provider_id ?? choices[0]?.ez_code_provider_id,
  );
  const linked = choices.find((p) => p.ez_code_provider_id === pid);
  const [model, setModel] = useState(
    editor.model ?? (base && targetModels(base)[0]) ?? "",
  );
  const [name, setName] = useState(editing ? base.name : "");
  const [id, setId] = useState(editing ? base.id : "");
  const [url, setUrl] = useState(base?.base_url ?? "");
  const [env, setEnv] = useState(base?.api_key_env ?? "");
  const [binary, setBinary] = useState(base?.executable ?? "");
  const [concurrency, setConcurrency] = useState(base?.concurrency ?? 2);
  const [tpm, setTpm] = useState(String(base?.tpm_limit ?? ""));
  const [rpm, setRpm] = useState(String(base?.rpm_limit ?? ""));
  const modelMenu = useId();
  const isLink = template === "ezcode",
    free = template === "free";
  const harness = isLink && linked ? linked.harness : free ? "opencode" : kind;
  const models = free
    ? freeIds(targets)
    : isLink
      ? (linked?.available_models ?? [])
      : [
          ...new Set(
            targets
              .filter((t) => t.harness === harness && !provider(t))
              .flatMap(targetModels),
          ),
        ];
  const suggested = safeId(model + "-" + harness);
  const key = id.trim() || suggested;
  const duplicate = !editing && targets.some((t) => t.id === key);
  const save = useMutation({
    mutationFn: async () => {
      if (remove && base) return api.deleteTarget(base.id);
      return api.saveTarget({
        ...(editing ? base : {}),
        id: key,
        name: name.trim() || harnesses[harness] + " · " + model,
        harness,
        model: model.trim(),
        executable: isLink ? "" : binary.trim(),
        ez_code_provider_id: isLink ? pid : null,
        concurrency,
        rpm_limit: rpm ? Number(rpm) : null,
        tpm_limit: tpm ? Number(tpm) : null,
        base_url: template === "endpoint" ? url.trim() : null,
        api_key_env: template === "endpoint" && env ? env.trim() : null,
      });
    },
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: ["targets"] });
      close();
    },
  });
  if (remove && base)
    return (
      <Modal title="타깃 등록 해제" close={close}>
        <p>
          {base.name}의 ez-bench 등록을 해제합니다. 하네스 원본과 기존 실행
          기록은 유지됩니다.
        </p>
        <Alert>{save.error?.message}</Alert>
        <div className="row end">
          <button onClick={close}>취소</button>
          <button
            className="danger"
            disabled={save.isPending}
            onClick={() => save.mutate()}
          >
            등록 해제
          </button>
        </div>
      </Modal>
    );
  return (
    <Modal
      title={editing ? "타깃 수정" : isLink ? "ez-code 타깃 연결" : "타깃 등록"}
      close={close}
    >
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <label>
          템플릿
          <select
            value={template}
            disabled={editing}
            onChange={(e) => {
              setTemplate(e.target.value);
              setModel("");
              setBinary("");
            }}
          >
            <option value="native">독립 실행 · 네이티브 설정</option>
            <option value="endpoint">독립 실행 · OpenAI 호환 서버</option>
            <option value="free">OpenCode · 무료 모델</option>
            <option value="ezcode" disabled={!choices.length}>
              ez-code · Provider 연결
            </option>
          </select>
        </label>
        {isLink ? (
          <>
            <label>
              Provider
              <select
                value={pid || ""}
                disabled={editing}
                onChange={(e) => {
                  setPid(e.target.value);
                  setModel("");
                }}
              >
                {choices.map((t) => (
                  <option key={t.id} value={t.ez_code_provider_id!}>
                    {t.name} · {t.available_models.length}개 모델
                  </option>
                ))}
              </select>
            </label>
            <small>
              현재 Provider 설정을 읽고 실행할 때마다 버전과 설정 지문을
              고정합니다. ez-code에는 쓰지 않습니다.
            </small>
          </>
        ) : (
          !free && (
            <label>
              하네스
              <select
                value={kind}
                disabled={editing}
                onChange={(e) => {
                  setKind(e.target.value as HarnessKind);
                  setModel("");
                  setBinary("");
                }}
              >
                {(["opencode", "pi", "omp"] as const).map((t) => (
                  <option key={t} value={t}>
                    {harnesses[t]}
                  </option>
                ))}
              </select>
            </label>
          )
        )}
        <label>
          모델 ID
          {isLink ? (
            <select
              required
              value={model}
              onChange={(e) => setModel(e.target.value)}
            >
              <option value="">모델 선택</option>
              {models.map((m) => (
                <option key={m}>{m}</option>
              ))}
            </select>
          ) : (
            <>
              <input
                required
                list={modelMenu}
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder={free ? "opencode/모델명-free" : "provider/model"}
              />
              <datalist id={modelMenu}>
                {models.map((m) => (
                  <option key={m}>{m}</option>
                ))}
              </datalist>
            </>
          )}
        </label>
        {free && (
          <small>
            감지된 무료 모델 {models.length}개 · OpenCode에서 무료로 표시한 모델
            ID를 입력할 수 있습니다. 가격과 제공 여부는 실행 전에 확인하세요.
          </small>
        )}
        {template === "endpoint" && (
          <>
            <label>
              Base URL
              <input
                required
                type="url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="http://host.docker.internal:8000/v1"
              />
            </label>
            <label>
              API 키 환경변수 이름
              <input
                pattern="[A-Za-z_][A-Za-z0-9_]*"
                placeholder="MODEL_API_KEY"
                value={env}
                onChange={(e) => setEnv(e.target.value)}
                autoComplete="off"
              />
              <small>서버 프로세스에 설정한 변수 이름만 입력하세요.</small>
            </label>
          </>
        )}
        <div className="form-row">
          <label>
            타깃 ID
            <input
              value={id}
              disabled={editing}
              onChange={(e) => setId(e.target.value)}
              placeholder={suggested}
            />
          </label>
          <label>
            표시 이름
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={harnesses[harness] + " · " + model}
            />
          </label>
        </div>
        {duplicate && (
          <Alert>이미 등록된 ID입니다. 다른 ID를 입력하세요.</Alert>
        )}
        <details>
          <summary>실행 파일과 처리량</summary>
          <div className="stack">
            {!isLink && (
              <label>
                Linux ELF 경로
                <input
                  value={binary}
                  onChange={(e) => setBinary(e.target.value)}
                  placeholder="PATH에서 자동 탐색"
                />
              </label>
            )}
            <div className="form-row">
              <label>
                동시 실행 한도
                <input
                  type="number"
                  value={concurrency}
                  min={1}
                  max={32}
                  onChange={(e) => setConcurrency(+e.target.value)}
                />
              </label>
              <label>
                분당 시작·요청 한도
                <input
                  type="number"
                  value={rpm}
                  min={1}
                  onChange={(e) => setRpm(e.target.value)}
                  placeholder="제한 없음"
                />
              </label>
            </div>
            <label>
              분당 토큰 한도
              <input
                type="number"
                value={tpm}
                min={1000}
                onChange={(e) => setTpm(e.target.value)}
                placeholder="제한 없음"
              />
            </label>
            <small>
              요청·토큰 한도는 같은 계측 프록시의 서버 주소별로 적용합니다. 최근
              1분 동안 보고된 토큰이 한도에 도달하면 다음 요청부터 대기합니다.
              처리 중인 요청으로 한도를 넘을 수 있습니다.
            </small>
          </div>
        </details>
        <Alert>{save.error?.message}</Alert>
        <div className="row end">
          <button type="button" onClick={close}>
            취소
          </button>
          <button
            className="primary"
            disabled={save.isPending || duplicate || !model.trim() || !key}
          >
            저장
          </button>
        </div>
      </form>
    </Modal>
  );
}

function TargetRow({
  t,
  open,
}: {
  t: TargetSpec;
  open: (action: Editor) => void;
}) {
  const [chosen, setChosen] = useState("");
  const models = targetModels(t);
  const model = models.includes(chosen) ? chosen : models[0];
  const local = t.source === "yaml";
  return (
    <div className="target-row">
      <div className="shrink">
        <div className="row nowrap">
          <Harness kind={t.harness} iconOnly />
          <strong>{t.name}</strong>
        </div>
        <small>
          {t.id} {t.linked && " · ez-code 연결"}
        </small>
      </div>
      <div className="shrink">
        {t.binary_exists ? (
          <span className="state good">
            <CircleCheck />
            ELF 감지
          </span>
        ) : (
          <span className="state warn">
            <CircleDashed />
            실행 파일 미감지
          </span>
        )}
        <small>
          {t.provider_version || harnesses[t.harness]}
          {t.catalog_state ? " · " + t.catalog_state : ""}
        </small>
      </div>
      <div className="shrink">
        <select
          disabled={!models.length}
          aria-label={t.name + " 모델"}
          value={model ?? ""}
          onChange={(e) => setChosen(e.target.value)}
        >
          {!models.length && <option>모델 미감지</option>}
          {models.map((m) => (
            <option key={m}>{m}</option>
          ))}
        </select>
        <small>
          {models.length}개 모델 ·{" "}
          {t.variants[model]?.join(" / ") || "기본 추론 강도"}
        </small>
      </div>
      <div className="row end">
        {local ? (
          <>
            <button
              className="icon"
              aria-label={t.name + " 수정"}
              onClick={() => open({ base: t })}
            >
              <Pencil />
            </button>
            <button
              className="icon remove"
              aria-label={t.name + " 삭제"}
              onClick={() => open({ base: t, remove: true })}
            >
              <Trash2 />
            </button>
          </>
        ) : (
          <button
            disabled={provider(t) && !model}
            onClick={() => open({ base: t, model })}
          >
            {provider(t) ? (
              <>
                <Link2 />
                연결
              </>
            ) : (
              <>
                <Plus />
                등록
              </>
            )}
          </button>
        )}
        {t.catalog_state === "unavailable" ? (
          <span className="warn">연동 불가</span>
        ) : (
          <a className="btn" href={launchUrl(t.id, model)}>
            <Play size={14} />
            실행 설정
          </a>
        )}
      </div>
      <details>
        <summary>구성 정보</summary>
        <dl>
          <dt>실행 파일</dt>
          <dd>{t.executable || "미감지"}</dd>
          <dt>Provider</dt>
          <dd>{t.ez_code_provider_id ?? "독립"}</dd>
          <dt>관리 방식</dt>
          <dd>{t.management || t.source}</dd>
          <dt>배포 확인</dt>
          <dd>
            {t.distribution_verified == null
              ? "정보 없음"
              : t.distribution_verified
                ? "확인됨"
                : "미확인"}
          </dd>
          <dt>하네스 상태</dt>
          <dd>{t.lifecycle || "정보 없음"}</dd>
          <dt>동시 실행</dt>
          <dd>{t.concurrency}건</dd>
        </dl>
        {t.notes && <p>{t.notes}</p>}
      </details>
    </div>
  );
}

export function TargetsCatalogView({ params }: { params: URLSearchParams }) {
  const catalog = useCatalog();
  const cache = useQueryClient();
  const [editor, setEditor] = useState<Editor | null>(null);
  const [q, setQ] = useState(params.get("model") ?? "");
  const probe = useMutation({
    mutationFn: () => api.targets(true),
    onSuccess: (data) => cache.setQueryData(["targets"], data),
  });
  if (!catalog.data) return <Loading />;
  const targets = targetsBySource(catalog.data.targets);
  const matching = targets.filter((t) =>
    [t.name, t.id, t.model, t.harness, ...t.available_models].some((s) =>
      s.toLowerCase().includes(q.toLowerCase()),
    ),
  );
  const groups = [
    { name: "등록 타깃", items: matching.filter((t) => t.source === "yaml") },
    { name: "ez-code Provider", items: matching.filter(provider) },
    { name: "로컬 하네스", items: matching.filter((t) => t.source === "cli") },
  ];
  return (
    <>
      <Title
        title="타깃 관리"
        sub="독립 타깃을 만들거나 ez-code의 모델과 하네스를 연결하세요."
      >
        <button disabled={probe.isPending} onClick={() => probe.mutate()}>
          <RefreshCw className={probe.isPending ? "spin" : ""} />
          모델 탐색
        </button>
        <button className="primary" onClick={() => setEditor({})}>
          <Plus />
          타깃 등록
        </button>
      </Title>
      <div className="spread">
        <input
          className="target-search"
          type="search"
          aria-label="타깃 검색"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="타깃, 하네스, 모델 검색"
        />
        <a className="text-link" href="#/usage">
          ez-code 실사용 통계
          <ArrowUpRight size={15} />
        </a>
      </div>
      <Alert>{probe.error?.message}</Alert>
      {groups.map((g) => (
        <Panel
          key={g.name}
          title={
            <>
              {g.name} <span className="count">{g.items.length}</span>
            </>
          }
        >
          {g.items.length ? (
            g.items.map((t) => <TargetRow key={t.id} t={t} open={setEditor} />)
          ) : (
            <p className="sub">
              {q
                ? "검색 결과가 없습니다."
                : g.name === "ez-code Provider"
                  ? "ez-code 인스턴스가 없어도 독립 타깃을 사용할 수 있습니다."
                  : "표시할 타깃이 없습니다."}
            </p>
          )}
        </Panel>
      ))}
      {editor && (
        <TargetEditor
          editor={editor}
          close={() => setEditor(null)}
          targets={targets}
        />
      )}
    </>
  );
}
