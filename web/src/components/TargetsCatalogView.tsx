import { useState } from "react";
import { api } from "../api";
import type { BenchmarkSpec, HarnessKind, TargetsResponse } from "../types";

interface Props {
  targetsInfo: TargetsResponse | null;
  benchmarks: BenchmarkSpec[];
  onRefresh: () => Promise<void>;
}

export function TargetsCatalogView({ targetsInfo, benchmarks, onRefresh }: Props) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [harness, setHarness] = useState<HarnessKind>("opencode");
  const [model, setModel] = useState("pics/PICS LLM");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKeyEnv, setApiKeyEnv] = useState("");
  const [concurrency, setConcurrency] = useState(2);
  const [rpmLimit, setRpmLimit] = useState("");
  const [bundleExportPath, setBundleExportPath] = useState("/tmp/ez-bench-bundle.tar.gz");
  const [bundleImportPath, setBundleImportPath] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [busyBench, setBusyBench] = useState<string | null>(null);

  const handleAddTarget = async () => {
    if (!id.trim() || !model.trim()) return;
    setMsg(null);
    await api.saveTarget({
      id: id.trim(),
      name: name.trim() || `${harness} · ${model}`,
      harness,
      model: model.trim(),
      base_url: baseUrl.trim() || null,
      api_key_env: apiKeyEnv.trim() || null,
      concurrency,
      rpm_limit: rpmLimit ? Number(rpmLimit) : null,
      pin_single_model: true,
      profile_mode: "stock",
    });
    setId("");
    setName("");
    setMsg("타깃을 targets.yaml에 저장했습니다.");
    await onRefresh();
  };

  const handlePrefetch = async (bid: string) => {
    setBusyBench(bid);
    setMsg(null);
    try {
      const res = await api.prefetchBenchmark(bid, false);
      setMsg(`Prefetch 완료 (${bid}): ${JSON.stringify(res)}`);
      await onRefresh();
    } catch (e) {
      setMsg(`Prefetch 실패: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusyBench(null);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">등록된 타깃 (ez-code 하이브리드 + targets.yaml)</h2>
            <div className="sub">
              ez-code 인스턴스: {targetsInfo?.ez_code_instance_root || "미감지"} · Daemon:{" "}
              {targetsInfo?.ez_code_daemon.connected ? "연결됨" : "오프라인"}
            </div>
          </div>
          <button className="btn sm" onClick={() => void onRefresh()}>
            새로고침
          </button>
        </div>

        {msg && (
          <div className="pill info" style={{ marginBottom: 10 }}>
            {msg}
          </div>
        )}

        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>하네스</th>
              <th>모델</th>
              <th>소스</th>
              <th>바이너리 (ELF)</th>
              <th className="num">동시성 / RPM</th>
              <th className="num">동작</th>
            </tr>
          </thead>
          <tbody>
            {(targetsInfo?.targets || []).map((t) => (
              <tr key={t.id}>
                <td>
                  <strong>{t.id}</strong>
                  <div className="sub">{t.name}</div>
                </td>
                <td>{t.harness}</td>
                <td>{t.model}</td>
                <td>
                  <span className="pill">{t.source}</span>
                </td>
                <td>
                  {t.binary_exists ? (
                    <span className="pill good">OK · {t.binary_glibc_max || "ELF"}</span>
                  ) : (
                    <span className="pill bad">없음</span>
                  )}
                </td>
                <td className="num">
                  {t.concurrency} / {t.rpm_limit ?? "∞"}
                </td>
                <td className="num">
                  {t.source === "yaml" && (
                    <button
                      className="btn sm danger"
                      onClick={async () => {
                        await api.deleteTarget(t.id);
                        await onRefresh();
                      }}
                    >
                      삭제
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <div className="card-header">
          <h3 className="card-title">커스텀 타깃 추가 (targets.yaml · 비밀값은 환경변수 이름만 저장)</h3>
          <button className="btn sm primary" onClick={handleAddTarget}>
            타깃 저장
          </button>
        </div>
        <div className="form-grid">
          <div className="field">
            <label>타깃 ID</label>
            <input value={id} onChange={(e) => setId(e.target.value)} placeholder="예: pics-opencode" />
          </div>
          <div className="field">
            <label>표시 이름</label>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="OpenCode · PICS LLM" />
          </div>
          <div className="field">
            <label>하네스</label>
            <select value={harness} onChange={(e) => setHarness(e.target.value as HarnessKind)}>
              <option value="opencode">opencode</option>
              <option value="pi">pi</option>
              <option value="omp">omp</option>
              <option value="codex">codex</option>
              <option value="claude">claude</option>
            </select>
          </div>
          <div className="field">
            <label>모델 ID</label>
            <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="pics/PICS LLM" />
          </div>
          <div className="field">
            <label>업스트림 Base URL (선택 · 계측 프록시용)</label>
            <input
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://llm.internal/v1"
            />
          </div>
          <div className="field">
            <label>API 키 환경변수명 (선택)</label>
            <input
              value={apiKeyEnv}
              onChange={(e) => setApiKeyEnv(e.target.value)}
              placeholder="PICS_API_KEY"
            />
          </div>
          <div className="field">
            <label>최대 동시성</label>
            <input
              type="number"
              min={1}
              max={16}
              value={concurrency}
              onChange={(e) => setConcurrency(Number(e.target.value) || 2)}
            />
          </div>
          <div className="field">
            <label>RPM 상한 (선택)</label>
            <input
              type="number"
              min={1}
              value={rpmLimit}
              onChange={(e) => setRpmLimit(e.target.value)}
              placeholder="무제한"
            />
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h3 className="card-title">6대 벤치마크 카탈로그 & 오프라인 캐시 상태</h3>
        </div>
        <table>
          <thead>
            <tr>
              <th>벤치마크</th>
              <th>Harbor 데이터셋</th>
              <th>단계</th>
              <th>캐시 상태</th>
              <th className="num">사전 캐시</th>
            </tr>
          </thead>
          <tbody>
            {benchmarks.map((b) => (
              <tr key={b.id}>
                <td>
                  <strong>{b.name}</strong>
                  <div className="sub">{b.description}</div>
                </td>
                <td>
                  <code>{b.harbor_dataset}</code>
                </td>
                <td>
                  <span className={`pill ${b.phase === 1 ? "good" : "info"}`}>Phase {b.phase}</span>
                </td>
                <td>
                  {b.cached ? (
                    <span className="pill good">캐시됨 ({b.cached_task_count})</span>
                  ) : (
                    <span className="pill warn">미캐시</span>
                  )}
                </td>
                <td className="num">
                  <button
                    className="btn sm"
                    disabled={busyBench === b.id}
                    onClick={() => handlePrefetch(b.id)}
                  >
                    {busyBench === b.id ? "다운로드 중..." : "Prefetch"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">에어갭 오프라인 번들 (tar.gz Export / Import)</h3>
        </div>
        <div className="form-grid">
          <div className="field">
            <label>번들 내보내기 경로 (캐시된 벤치마크 전체)</label>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                style={{ flex: 1 }}
                value={bundleExportPath}
                onChange={(e) => setBundleExportPath(e.target.value)}
              />
              <button
                className="btn sm"
                onClick={async () => {
                  const cachedIds = benchmarks.filter((b) => b.cached).map((b) => b.id);
                  if (cachedIds.length === 0) {
                    setMsg("내보낼 캐시 벤치마크가 없습니다.");
                    return;
                  }
                  const res = await api.exportBundle(bundleExportPath, cachedIds);
                  setMsg(`번들 생성 완료: ${String(res.bundle_path)} (sha256=${String(res.sha256).slice(0, 12)}...)`);
                }}
              >
                Export
              </button>
            </div>
          </div>
          <div className="field">
            <label>번들 가져오기 경로 (.tar.gz)</label>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                style={{ flex: 1 }}
                value={bundleImportPath}
                onChange={(e) => setBundleImportPath(e.target.value)}
                placeholder="/path/to/ez-bench-bundle.tar.gz"
              />
              <button
                className="btn sm"
                disabled={!bundleImportPath.trim()}
                onClick={async () => {
                  const res = await api.importBundle(bundleImportPath.trim());
                  setMsg(`번들 가져오기 완료 -> ${String(res.imported_to)}`);
                  await onRefresh();
                }}
              >
                Import
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
