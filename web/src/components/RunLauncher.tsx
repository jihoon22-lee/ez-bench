import { useEffect, useState } from "react";
import { api } from "../api";
import type {
  BenchmarkSpec,
  ExecutionMode,
  PresetSpec,
  ProfileMode,
  RunRecord,
  TargetSpec,
} from "../types";

interface Props {
  targets: TargetSpec[];
  benchmarks: BenchmarkSpec[];
  presets: PresetSpec[];
  onLaunched: (run: RunRecord) => void;
}

export function RunLauncher({ targets, benchmarks, presets, onLaunched }: Props) {
  const [name, setName] = useState("");
  const [selectedTargets, setSelectedTargets] = useState<string[]>(() =>
    targets.slice(0, 3).map((t) => t.id),
  );
  useEffect(() => {
    setSelectedTargets((prev) => (prev.length === 0 && targets.length > 0 ? targets.slice(0, 3).map((t) => t.id) : prev));
  }, [targets]);
  const [preset, setPreset] = useState<string>("sanity");
  const [customBenchmarks, setCustomBenchmarks] = useState<string[]>(["ez-sanity"]);
  const [repeats, setRepeats] = useState<string>("");
  const [profileMode, setProfileMode] = useState<ProfileMode>("stock");
  const [thinkingLevel, setThinkingLevel] = useState<string>("");
  const [pinSingleModel, setPinSingleModel] = useState(true);
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("harbor_offline");
  const [concurrency, setConcurrency] = useState(2);
  const [timeoutSec, setTimeoutSec] = useState(600);
  const [useProxy, setUseProxy] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const toggleTarget = (id: string) => {
    setSelectedTargets((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const toggleBenchmark = (id: string) => {
    setCustomBenchmarks((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const activePreset = presets.find((p) => p.id === preset);

  const handleLaunch = async () => {
    if (selectedTargets.length === 0) {
      setError("비교할 타깃(모델 × 하네스)을 1개 이상 선택하세요.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const payload: Record<string, unknown> = {
        name,
        target_ids: selectedTargets,
        preset,
        benchmarks: preset === "custom" ? customBenchmarks : [],
        repeats: repeats ? Number(repeats) : null,
        profile_mode: profileMode,
        thinking_level: thinkingLevel.trim() || null,
        pin_single_model: pinSingleModel,
        execution_mode: executionMode,
        guardrails: {
          default_concurrency: concurrency,
          task_timeout_sec: timeoutSec,
          use_metering_proxy: useProxy,
        },
      };
      const res = await api.createRun(payload);
      onLaunched(res.run);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">새 벤치마크 실행 구성</h2>
          <button className="btn primary" disabled={submitting} onClick={handleLaunch}>
            {submitting ? "실행 생성 중..." : "벤치마크 실행 시작"}
          </button>
        </div>

        {error && <div className="error-banner" style={{ marginBottom: 12 }}>{error}</div>}

        <div className="form-grid" style={{ marginBottom: 14 }}>
          <div className="field">
            <label>실행 이름 (선택)</label>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="예: PICS LLM · opencode vs pi vs omp"
            />
          </div>
          <div className="field">
            <label>프리셋 티어</label>
            <select value={preset} onChange={(e) => setPreset(e.target.value)}>
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label>실행 백엔드</label>
            <select
              value={executionMode}
              onChange={(e) => setExecutionMode(e.target.value as ExecutionMode)}
            >
              <option value="harbor_offline">Harbor 오프라인 Docker (표준 격리)</option>
              <option value="ez_code_daemon">ez-code Daemon 경유 (전체 스택 비교)</option>
              <option value="mock">Mock 시뮬레이터 (UI·파이프라인 빠른 점검)</option>
            </select>
          </div>
          <div className="field">
            <label>반복 횟수 (비우면 프리셋 기본값)</label>
            <input
              type="number"
              min={1}
              max={10}
              value={repeats}
              onChange={(e) => setRepeats(e.target.value)}
              placeholder={activePreset ? `기본 ${activePreset.repeats}회` : "1"}
            />
          </div>
        </div>

        {activePreset && (
          <div className="sub" style={{ marginBottom: 14 }}>
            <strong>{activePreset.name}:</strong> {activePreset.description} ({activePreset.recommended_use})
          </div>
        )}

        <div className="section-label">1. 비교 타깃 선택 (Model × Harness)</div>
        <div className="check-grid" style={{ marginBottom: 16 }}>
          {targets.map((t) => {
            const checked = selectedTargets.includes(t.id);
            return (
              <label key={t.id} className={`check-card ${checked ? "selected" : ""}`}>
                <input type="checkbox" checked={checked} onChange={() => toggleTarget(t.id)} />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600, fontSize: 13 }}>{t.name}</div>
                  <div className="sub">
                    {t.harness} · {t.model}
                  </div>
                  <div className="sub">
                    src={t.source} · {t.binary_exists ? `ELF ${t.binary_glibc_max || "OK"}` : "바이너리 미확인"}
                  </div>
                </div>
              </label>
            );
          })}
        </div>

        {preset === "custom" && (
          <>
            <div className="section-label">2. 커스텀 벤치마크 선택</div>
            <div className="check-grid" style={{ marginBottom: 16 }}>
              {benchmarks.map((b) => {
                const checked = customBenchmarks.includes(b.id);
                return (
                  <label key={b.id} className={`check-card ${checked ? "selected" : ""}`}>
                    <input type="checkbox" checked={checked} onChange={() => toggleBenchmark(b.id)} />
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 13 }}>
                        {b.name} <span className="sub">P{b.phase}</span>
                      </div>
                      <div className="sub">
                        {b.cached ? `캐시됨 (${b.cached_task_count}문제)` : "미캐시 (prefetch 필요)"}
                      </div>
                    </div>
                  </label>
                );
              })}
            </div>
          </>
        )}

        <div className="section-label">하네스 공정성 & 가드레일 설정</div>
        <div className="form-grid">
          <div className="field">
            <label>하네스 프로필 모드</label>
            <select
              value={profileMode}
              onChange={(e) => setProfileMode(e.target.value as ProfileMode)}
            >
              <option value="stock">순정 격리 (Stock · 공정 비교 기본)</option>
              <option value="user">실사용 프로필 스냅샷 (User · 스킬/확장 포함)</option>
            </select>
          </div>
          <div className="field">
            <label>Thinking / 추론 강도 (선택)</label>
            <select value={thinkingLevel} onChange={(e) => setThinkingLevel(e.target.value)}>
              <option value="">하네스 기본값</option>
              <option value="off">off</option>
              <option value="low">low</option>
              <option value="medium">medium</option>
              <option value="high">high</option>
              <option value="xhigh">xhigh</option>
            </select>
          </div>
          <div className="field">
            <label>타깃당 동시성 (Concurrency)</label>
            <input
              type="number"
              min={1}
              max={16}
              value={concurrency}
              onChange={(e) => setConcurrency(Number(e.target.value) || 1)}
            />
          </div>
          <div className="field">
            <label>태스크 타임아웃 (초)</label>
            <input
              type="number"
              min={30}
              max={3600}
              value={timeoutSec}
              onChange={(e) => setTimeoutSec(Number(e.target.value) || 600)}
            />
          </div>
        </div>

        <div style={{ display: "flex", gap: 18, marginTop: 12, flexWrap: "wrap", fontSize: 13 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={pinSingleModel}
              onChange={(e) => setPinSingleModel(e.target.checked)}
            />
            단일 모델 강제 고정 (OMP smol/slow/plan 이탈 차단 + --offline)
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={useProxy}
              onChange={(e) => setUseProxy(e.target.checked)}
            />
            호스트 투명 계측 프록시 사용 (동일 기준 TTFT·tok/s·하네스 세금 측정)
          </label>
        </div>
      </div>
    </div>
  );
}
