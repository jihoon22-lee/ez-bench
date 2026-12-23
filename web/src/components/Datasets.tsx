import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Download, PackageCheck } from "lucide-react";
import { api, qs } from "../api";
import { useBenchmarks } from "../data";
import { list, toggle } from "../lib";
import type { BenchmarkSpec } from "../types";
import { Alert, Loading, Panel, Title } from "./UI";

function CacheRow({ spec: b }: { spec: BenchmarkSpec }) {
  const [images, setImages] = useState(false);
  const cache = useQueryClient();
  const load = useMutation({
    mutationFn: async () => {
      const info = await api.prefetch(b.id, images);
      if (info.returncode !== 0)
        throw new Error(info.stderr_tail || "데이터셋을 가져오지 못했습니다.");
      return info;
    },
    onSuccess: () => {
      for (const key of ["benchmarks", "tasks", "preview"])
        void cache.invalidateQueries({ queryKey: [key] });
    },
  });
  return (
    <Panel
      className="dataset"
      title={b.name}
      meta={
        <span className={"badge " + (b.cached ? "passed" : "")}>
          {b.cached ? b.cached_task_count + "건 캐시" : "미캐시"}
        </span>
      }
    >
      <small>
        {b.harbor_dataset} · {b.family}
      </small>
      <p>{b.description}</p>
      <div className="row">
        {b.metrics_focus.map((f) => (
          <span className="tag" key={f}>
            {f}
          </span>
        ))}
      </div>
      <div className="stack tight">
        <label className="check">
          <input
            type="checkbox"
            checked={images}
            onChange={(e) => setImages(e.target.checked)}
          />
          Docker 이미지도 준비
        </label>
        <div className="row">
          <button disabled={load.isPending} onClick={() => load.mutate()}>
            <Download />
            {load.isPending ? "준비 중" : b.cached ? "캐시 갱신" : "캐시 준비"}
          </button>
          {b.cached && (
            <a className="text-link" href={"#/new?" + qs({ benchmark: b.id })}>
              실행 설정
              <ArrowUpRight size={15} />
            </a>
          )}
        </div>
        <Alert>{load.error?.message}</Alert>
        {load.data && (
          <small className="good">
            캐시 {load.data.cached_tasks}건 · 이미지 {load.data.built_images}개
            준비
          </small>
        )}
      </div>
    </Panel>
  );
}
function Offline({ specs }: { specs: BenchmarkSpec[] }) {
  const [mode, setMode] = useState<"preflight" | "export" | "import">(
    "preflight",
  );
  const [benchmarks, setBids] = useState(["ez-sanity"]);
  const [tasks, setTasks] = useState("");
  const [file, setFile] = useState("");
  const [digest, setDigest] = useState("");
  const [images, setImages] = useState(true);
  const [refs, setRefs] = useState("");
  const cache = useQueryClient();
  const payload = { benchmarks, task_ids: list(tasks) };
  const check = useMutation({ mutationFn: () => api.preflight(payload) });
  const bundle = useMutation({
    mutationFn: () =>
      mode === "import"
        ? api.bundle("import", { bundle_path: file, sha256: digest || null })
        : api.bundle("export", {
            ...payload,
            output_path: file,
            prepare_images: images,
            docker_images: list(refs),
          }),
    onSuccess: () => {
      if (mode === "import")
        for (const key of ["benchmarks", "tasks", "preview"])
          void cache.invalidateQueries({ queryKey: [key] });
    },
  });
  const busy = check.isPending || bundle.isPending;
  function clear() {
    check.reset();
    bundle.reset();
  }
  return (
    <Panel
      title={
        <>
          <PackageCheck />
          폐쇄망 도구
        </>
      }
    >
      <div className="stack">
        <div className="segmented">
          {(["preflight", "export", "import"] as const).map((m, i) => (
            <button
              disabled={busy}
              aria-pressed={mode === m}
              key={m}
              onClick={() => {
                clear();
                setMode(m);
                setFile("");
              }}
            >
              {["사전 진단", "번들 내보내기", "번들 가져오기"][i]}
            </button>
          ))}
        </div>
        <fieldset className="stack" disabled={busy} onChange={clear}>
          {mode !== "import" && (
            <>
              <div className="form-row">
                {specs.map((b) => (
                  <label className="check" key={b.id}>
                    <input
                      type="checkbox"
                      checked={benchmarks.includes(b.id)}
                      onChange={() => setBids(toggle(benchmarks, b.id))}
                    />
                    {b.name}
                  </label>
                ))}
              </div>
              <label>
                과제 ID
                <textarea
                  rows={2}
                  placeholder="비워두면 전체 과제를 사용합니다. 쉼표 또는 줄바꿈으로 구분하세요."
                  value={tasks}
                  onChange={(e) => setTasks(e.target.value)}
                />
              </label>
            </>
          )}
          {mode === "preflight" ? (
            <small>
              캐시와 이미지가 있으면 외부 네트워크를 차단한 임시 컨테이너에서
              런타임을 확인합니다. 모델은 호출하지 않습니다.
            </small>
          ) : (
            <>
              <label>
                서버의 번들 파일 경로
                <input
                  value={file}
                  onChange={(e) => setFile(e.target.value)}
                  placeholder="~/ez-bench-bundle.tar.gz"
                />
              </label>
              {mode === "import" ? (
                <>
                  <label>
                    검증할 SHA-256
                    <input
                      value={digest}
                      onChange={(e) => setDigest(e.target.value)}
                      placeholder="신뢰하는 발신자의 체크섬"
                    />
                  </label>
                  <small>
                    검증 후 서버의 데이터셋 캐시와 Docker 이미지를 복원합니다.
                  </small>
                </>
              ) : (
                <>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={images}
                      onChange={(e) => setImages(e.target.checked)}
                    />
                    이미지 준비 및 포함 · 네트워크와 디스크 공간 사용
                  </label>
                  <label>
                    추가 이미지 태그
                    <input
                      value={refs}
                      placeholder="쉼표로 구분"
                      onChange={(e) => setRefs(e.target.value)}
                    />
                  </label>
                  <small>같은 이름의 기존 번들 파일은 교체됩니다.</small>
                </>
              )}
            </>
          )}
        </fieldset>
        <div>
          <button
            className="primary"
            disabled={
              busy ||
              (mode !== "import" && !benchmarks.length) ||
              (mode !== "preflight" && !file.trim())
            }
            onClick={() =>
              mode === "preflight" ? check.mutate() : bundle.mutate()
            }
          >
            {busy
              ? "처리 중"
              : mode === "preflight"
                ? "진단 시작"
                : mode === "import"
                  ? "서버로 가져오기"
                  : "서버에 저장"}
          </button>
        </div>
        <Alert>{(check.error || bundle.error)?.message}</Alert>
        {check.data && (
          <>
            <strong>
              {check.data.ready_count} / {check.data.total}건 준비됨
            </strong>
            <div className="scroll preflight">
              {check.data.tasks.map((r, i) => (
                <div key={i}>
                  <strong>{r.task_id ?? r.benchmark_id}</strong>
                  <small className={r.ready ? "good" : "warn"}>
                    {r.ready ? "준비됨" : r.reasons.join(" · ")}
                  </small>
                </div>
              ))}
            </div>
          </>
        )}
        {bundle.data && (
          <Alert tone="good">
            완료 · 파일 {Object.keys(bundle.data.manifest.files).length}개{" "}
            {bundle.data.sha256 && "· SHA-256 " + bundle.data.sha256}
          </Alert>
        )}
      </div>
    </Panel>
  );
}

export function Datasets() {
  const [offline, setOffline] = useState(false);
  const query = useBenchmarks();
  const specs = query.data?.benchmarks ?? [];
  return (
    <>
      <Title
        title="데이터셋"
        sub="과제를 미리 캐시하고 폐쇄망으로 옮길 준비를 확인하세요."
      />
      <div className="tabs">
        <button aria-pressed={!offline} onClick={() => setOffline(false)}>
          벤치마크 {specs.length}
        </button>
        <button aria-pressed={offline} onClick={() => setOffline(true)}>
          폐쇄망 · 번들
        </button>
      </div>
      <Alert>{query.error?.message}</Alert>
      {query.isPending ? (
        <Loading />
      ) : offline ? (
        <Offline specs={specs} />
      ) : (
        <div className="dataset-grid">
          {specs.map((b) => (
            <CacheRow spec={b} key={b.id} />
          ))}
        </div>
      )}
    </>
  );
}
