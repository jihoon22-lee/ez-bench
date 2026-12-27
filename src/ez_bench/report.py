"""Portable script-free reports. Browser charts use the same local SVG geometry."""

from __future__ import annotations

import json
from collections import Counter
from html import escape

from ez_bench.analysis.charts import LABELS, Chart, summary_charts, trend_charts
from ez_bench.analysis.compare import RunComparison
from ez_bench.models import (
    AdapterSnapshot,
    CellStats,
    ComparisonMatrix,
    PairwiseComparison,
    RunRecord,
    TrialRecord,
)
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.telemetry.diagnostics import COMPILER

CSS = """
:root{color-scheme:dark light;--bg:#0b0e12;--card:#13171e;--line:#2d3743;--text:#f1f4fa;--muted:#9daabc;--dim:#bfcbda;--blue:#7eb1ff;--green:#5bdeb0;--purple:#be9bff;--amber:#f6c26e;--red:#ff828d;--teal:#54d8df;--pink:#ed93d6;--ochre:#ffa171}
@media(prefers-color-scheme:light),print{:root{--bg:#f6f5ef;--card:#fffefa;--line:#deded7;--text:#1a2325;--muted:#606b6e;--dim:#3e4a4e;--blue:#2462c1;--green:#06795c;--purple:#784ec1;--amber:#975700;--red:#bc3646;--teal:#027e8b;--pink:#b63792;--ochre:#b64b14}}
*{box-sizing:border-box}
body{font:14px/1.55 system-ui,sans-serif;font-variant-numeric:tabular-nums;color:var(--text);background:var(--bg);margin:0}
main{max-width:1400px;margin:auto;padding:32px;overflow-wrap:anywhere}
h1,h2,p,figure{margin:0}h1{font-size:28px;line-height:1.4;margin:6px 0}h2{font-size:17px;margin-bottom:12px}
section,figure{min-width:0;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;break-inside:avoid}
section,.grid{margin-top:18px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}
.chip{display:inline-block;border-radius:8px;background:var(--line);margin:4px 7px 4px 0;padding:6px 10px}
.good,header strong{color:var(--green)}.warn{color:var(--amber)}.bad{color:var(--red)}
p,small,figcaption{color:var(--muted)}small{display:block;font-size:12px}figcaption{font-size:13px;margin-top:10px}
.scroll{overflow:auto;max-width:100%}
table{border-spacing:0;text-align:right;width:100%;font-size:13px;white-space:nowrap}
th,td{padding:11px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-size:12px;font-weight:600}
tr:last-child td{border:0}
th:first-child,td:first-child{text-align:left;white-space:normal;min-width:135px;max-width:300px}
.plot{width:100%;display:block;max-width:720px;margin:auto}
.legend{display:flex;gap:8px 14px;flex-wrap:wrap;font-size:12px;color:var(--dim);margin-top:8px}
i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
@media(max-width:800px){.grid{grid-template-columns:minmax(0,1fr)}main{padding:15px}section,figure{padding:15px}h1{font-size:23px}}
@media print{main{padding:0}.scroll{overflow:visible}table{font-size:8px;white-space:normal}th,td{padding:4px}th{font-size:8px}th:first-child,td:first-child{min-width:50px}section,figure{padding:9px}body{background:white}svg{print-color-adjust:exact}}
"""


def esc(value) -> str:
    return escape(redact_text(str(value))) if value is not None else "—"


def num(value: float | None, digits=1, suffix="") -> str:
    return "—" if value is None else f"{value:,.{digits}f}{suffix}"


def pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def adapter_html(snapshot: AdapterSnapshot | None) -> str:
    if not snapshot:
        return "기록 없음"
    extra = '<small class="warn">추가 인수 사용 · 재현 제한</small>' if snapshot.has_extra_args else ""
    return (
        f"<details><summary>v{snapshot.version}</summary>"
        f'<small style="white-space:normal;width:240px">{esc(" ".join(snapshot.options))}</small>'
        f"</details>{extra}"
    )


def summary_line(c: CellStats) -> str:
    tax = num(
        c.avg_system_prompt_bytes / 1024 if c.avg_system_prompt_bytes is not None else None, suffix=" KB"
    )
    return (
        f"{c.target_name} · pass {pct(c.pass_rate)} [{pct(c.wilson_low)}, {pct(c.wilson_high)}] "
        f"· mean@k {pct(c.mean_at_k)} · avg {num(c.avg_duration_sec, suffix='s')} · tax {tax} "
        f"· TTFT {num(c.avg_ttft_ms, suffix=' ms')} · tok/s {num(c.avg_tokens_per_sec)} "
        f"· proxy {c.proxy_trials}/{c.evaluated_trials}"
        f" · 종료 {c.finished_trials} (인프라 포함) · 프록시 완전 {esc(c.proxy_complete_trials)} · 하네스 완전 {esc(c.harness_complete_trials)}"
    )


def table(title: str, columns: list[str], rows: list[list[str]], note: str = "") -> str:
    head = "".join(f"<th>{esc(col)}</th>" for col in columns)
    body = "".join("<tr>" + "".join(f"<td>{col}</td>" for col in row) + "</tr>" for row in rows)
    if not rows:
        body = f'<tr><td colspan="{len(columns)}">비교할 표본이 없습니다.</td></tr>'
    return f'<section><h2>{esc(title)}</h2><div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div><small>{esc(note)}</small></section>'


def charts_html(charts: list[Chart]) -> str:
    figures = []
    for chart in charts:
        keys = "".join(
            f'<span><i style="background:var(--{color})"></i>{esc(label)}</span>'
            for color, label in chart.legend
        )
        title = chart.title
        if chart.id in ("time", "solved"):
            title += " · " + ("시간" if chart.id == "time" else "해결당 토큰")
        figures.append(
            f'<figure><h2>{esc(title)}</h2><div class="scroll">{chart.svg()}</div><div class="legend">{keys}</div><figcaption>{esc(chart.note)}</figcaption></figure>'
        )
    return '<div class="grid">' + "".join(figures) + "</div>"


def comparison_table(title: str, cells: list[CellStats]):
    rows = []
    for c in cells:
        ci = f"{pct(c.wilson_low)} – {pct(c.wilson_high)}" if c.pass_rate is not None else "—"
        scope = "" if c.benchmark_id == "ALL" else esc(c.benchmark_id) + " · "
        rows.append(
            [
                f"<strong>{scope}{esc(c.target_name)}</strong><small>{esc(c.harness.value)} · {esc(c.model)}</small>",
                f'<strong class="good">{pct(c.pass_rate)}</strong><small>{c.passed_trials}/{c.evaluated_trials}</small>',
                ci,
                f"{pct(c.mean_at_k)}<small>σ {num(c.task_std, 2)}</small>",
                f"{pct(c.pass_at_k)} / {pct(c.pass_all_k)}<small>k={c.planned_repeats} · {c.complete_tasks}개</small>",
                pct(c.consistency),
                f"{num(c.avg_duration_sec)}<small>p95 {num(c.p95_duration_sec)}</small>",
                f"{num(c.avg_ttft_ms)}<small>p95 {num(c.p95_ttft_ms)}</small>",
                num(c.avg_tokens_per_sec),
                num(c.avg_system_prompt_bytes / 1024 if c.avg_system_prompt_bytes is not None else None),
                num(c.avg_total_tokens, 0),
                num(c.tokens_per_solved, 0),
                num(c.avg_turns),
                f"{pct(c.tool_error_rate)} / {pct(c.edit_error_rate)}",
                str(c.infra_error_trials),
            ]
        )
    return table(
        title,
        [
            "타깃",
            "통과율",
            "Wilson 95% CI",
            "mean@k",
            "pass@k / pass^k",
            "일관성",
            "시간 (초)",
            "TTFT (ms)",
            "tok/s",
            "세금 (KB)",
            "평균 토큰",
            "해결당 토큰",
            "평균 턴",
            "도구 / 편집 오류율",
            "인프라",
        ],
        rows,
        "인프라 오류는 통과율에서 제외합니다. — 는 미수집 또는 계산 불가입니다. 반복 실행의 Wilson 구간은 개별 트라이얼 기준입니다.",
    )


def efficiency_table(cells: list[CellStats]) -> str:
    return table(
        "응답 분포와 효율",
        [
            "타깃",
            "요청 TTFT 표본",
            "요청 평균 / p50 / p90 / p95 / p99 (ms)",
            "속도 p10 / p50",
            "준비 / 실행 / 채점 (초)",
            "해결당 초",
            "실패 토큰",
            "이전 시도 토큰",
            "캐시 읽기",
            "보고 비용 (USD)",
        ],
        [
            [
                esc(c.target_name),
                str(c.latency_samples),
                " / ".join(num(c.request_latency[q]) for q in ("mean", "p50", "p90", "p95", "p99"))
                if c.request_latency
                else "—",
                f"{num(c.p10_tokens_per_sec)} / {num(c.p50_tokens_per_sec)}",
                f"{num(c.avg_setup_sec)} / {num(c.avg_agent_sec)} / {num(c.avg_verifier_sec)}",
                num(c.seconds_per_solved),
                num(c.failed_tokens, 0),
                num(c.previous_tokens, 0),
                pct(c.cache_read_ratio),
                num(c.total_cost_usd, 5),
            ]
            for c in cells
        ],
        "응답 분포는 관측된 요청 표본 기준입니다. 비용은 효율 표본의 하네스 보고액이며 일부 누락되면 표시하지 않습니다.",
    )


def coverage_table(cells: list[CellStats]):
    rows = [
        [
            esc(c.target_name),
            str(c.evaluated_trials),
            str(c.efficiency_trials),
            str(c.proxy_trials),
            str(c.complete_trials),
            str(c.finished_trials),
            esc(c.proxy_complete_trials),
            esc(c.harness_complete_trials),
            f"{c.usage_trials} / {c.ttft_trials} / {c.throughput_trials}",
            f"{c.ttft_samples} / {c.measured_requests}",
            str(c.http_requests),
            str(c.http_retries),
            f"{c.http_429_count} / {c.http_5xx_count} / {c.http_auth_error_count}",
        ]
        for c in cells
    ]
    return table(
        "계측 범위",
        [
            "타깃",
            "평가",
            "효율 비교",
            "프록시 관측",
            "완전 계측",
            "종료 (인프라 포함)",
            "프록시 완전",
            "하네스 완전",
            "사용량 / TTFT / 속도",
            "TTFT 표본 / 생성 요청",
            "HTTP",
            "재시도",
            "429 / 5xx / 인증",
        ],
        rows,
        "완전 계측은 평가 건수, 프록시·하네스 완전은 인프라 오류를 포함한 종료 건수가 분모입니다. HTTP 수치는 인프라 오류가 발생한 마지막 시도도 포함합니다. 엄격 계측은 불완전한 트라이얼을 효율 비교에서 제외합니다.",
    )


def paired_table(pairs: list[PairwiseComparison]):
    rows = []
    for p in pairs:
        interval = (
            f"{p.delta_ci_low * 100:+.1f} ~ {p.delta_ci_high * 100:+.1f}%p"
            if p.delta_ci_low is not None and p.delta_ci_high is not None
            else "—"
        )
        rows.append(
            [
                f"{esc(p.target_a)}<small>{esc(p.target_b)}</small>",
                esc(p.benchmark_id),
                str(p.shared_tasks),
                pct(p.a_pass_rate),
                pct(p.b_pass_rate),
                f"{p.delta_pass_rate * 100:+.1f}%p",
                interval,
                f"{esc(p.a_only_pass)} / {esc(p.b_only_pass)}",
                num(p.mcnemar_p_value, 5),
                num(p.holm_p_value, 5),
                str(len(p.improved)) + " / " + str(len(p.regressed)),
            ]
        )
    return table(
        "짝비교",
        [
            "A / B",
            "범위",
            "공통 과제",
            "A 통과율",
            "B 통과율",
            "차이 A−B",
            "부트스트랩 95% CI",
            "A만 / B만",
            "McNemar p",
            "Holm p",
            "A 개선 / 하락",
        ],
        rows,
        "과제별 평균 통과율 차이를 재표집합니다. 반복 실행은 McNemar 검정을 생략하며 공통 과제가 한 개면 구간을 표시하지 않습니다.",
    )


def document(title: str, intro: str, content: str, data: dict) -> str:
    # Embed only public aggregates as inert JSON. Keep paths, env names and raw traces out.
    raw = (
        json.dumps(redact_obj(data), ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width, initial-scale=1"/>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'"/>
<title>ez-bench · {esc(title)}</title><style>{CSS}</style></head>
<body><main><header><strong>ez-bench &nbsp; / &nbsp; 오프라인 리포트</strong><h1>{esc(title)}</h1>{intro}</header>
{content}</main><script type="application/json" id="ez-bench-data">{raw}</script></body></html>"""


def render_static_html_report(run: RunRecord, matrix: ComparisonMatrix, trials: list[TrialRecord]) -> str:
    cells = matrix.overall_by_target
    counts = Counter()
    for c in cells:
        counts.update(c.failure_breakdown)
    failures = "".join(
        f'<span class="chip">{esc(LABELS.get(cat, cat))} {n}</span>' for cat, n in counts.most_common()
    )
    intro = (
        f"<p>{esc(run.id)} · {esc(run.execution_mode.value)} · {esc(run.profile_mode.value)} · 계측 v{run.metrics_version} · {esc(run.guardrails.timeout_policy.value)} · {run.repeats}회 반복</p>"
        f"<p>진행 {run.completed_trials}/{run.total_trials} · 통과 {run.passed_trials} · 실패 {run.failed_trials} · 인프라 {run.infra_error_trials}</p>"
    )
    if run.diagnostic_of:
        intro += f'<p class="warn">실패 과제 재평가 · 원본 {esc(run.diagnostic_of)} · 최신 실측에서 제외</p>'
    if run.reanalysis_of:
        intro += f'<p class="warn">원본 {esc(run.reanalysis_of)}의 별도 재분석본입니다.</p>'
    if run.metrics_version < 2:
        intro += '<p class="warn">이전 버전의 계측값입니다. 턴·토큰 비교에는 재분석이 필요합니다.</p>'
    if run.execution_mode.value == "mock":
        intro += '<p class="warn">모의 실행 데이터입니다.</p>'
    parts = [
        charts_html(summary_charts(cells)),
        comparison_table("타깃별 지표", cells),
        coverage_table(cells),
        efficiency_table(cells),
        f"<section><h2>실패 분류</h2>{failures or '관측된 실패 없음'}</section>",
    ]
    if len(run.benchmarks) > 1:
        parts.append(comparison_table("벤치마크별 지표", matrix.cells))
    if len(cells) > 1:
        parts.append(paired_table(matrix.pairwise))
        if run.repeats > 1:
            parts.append(paired_table(matrix.balanced_pairwise).replace("짝비교", "반복 충족 짝비교", 1))
    versions = []
    for target in run.targets_snapshot:
        reported = sorted(
            {t.harness_version for t in trials if t.target_id == target.id and t.harness_version}
        )
        versions.append(
            [
                esc(target.name),
                esc(target.model),
                esc(target.thinking_level or "기본"),
                adapter_html(target.adapter_snapshot),
                esc(target.provider_version),
                esc(", ".join(reported) or None),
                esc(target.binary_digest[:12] if target.binary_digest else None),
                esc(target.config_digest[:12] if target.config_digest else None),
            ]
        )
    parts.append(
        table(
            "실행 파일과 설정",
            ["타깃", "모델", "추론 강도", "어댑터 계획", "등록 버전", "실행 버전", "ELF 지문", "설정 지문"],
            versions,
            "등록 버전은 Provider의 메타데이터입니다. 실제 실행 파일이 보고한 버전과 다를 수 있습니다.",
        )
    )
    details = []
    for t in trials:
        d = t.diagnostics
        location = COMPILER.search(d.first_diagnostic) if d else None
        issue = esc(d.submission_issue if d else None)
        if d and d.build_failed and not d.submission_issue:
            issue = "빌드 실패 · 원인 미상"
        if location:
            issue += f"<small>{location[1]}행" + (f" {location[2]}열" if location[2] else "") + "</small>"
        details.append(
            [
                esc(t.task_id) + f"<small>{esc(t.benchmark_id)}</small>",
                esc(t.target_id),
                str(t.repeat_index + 1),
                esc(t.status.value),
                esc(d.agent_termination if d else t.termination_reason),
                esc(t.verifier_status)
                + (f"<small>{esc(d.verifier_error)}</small>" if d and d.verifier_error else ""),
                esc(d.score if d else None),
                issue,
                "<br>".join(map(esc, d.warning_codes))
                + (f"<small>{esc(d.input_tool)}</small>" if d.input_tool else "")
                if d and d.warning_codes
                else "—",
                esc(d.provider_version if d else None),
                esc(t.harness_version),
                esc(d.version_status if d else None),
                adapter_html(t.adapter_snapshot)
                + (f"<small>{esc(t.adapter_status)}</small>" if t.adapter_status else ""),
                esc(d.repeated_tool_name_errors if d else None),
                esc(t.telemetry_status),
                ("완전" if d.proxy_complete else "불완전") if d else "—",
                ("완전" if d.harness_complete else "불완전") if d else "—",
                esc(t.failure_category.value),
                num(t.effective_timeout_sec),
                num(t.metrics.duration_sec),
                esc(t.diff_status),
            ]
        )
    parts.append(
        table(
            "트라이얼별 결과",
            [
                "과제",
                "타깃",
                "회차",
                "결과",
                "에이전트 종료",
                "채점기",
                "유효 점수",
                "제출 코드",
                "경고",
                "등록 버전",
                "실행 버전",
                "버전 대조",
                "시도 어댑터",
                "중복 도구명 오류",
                "계측",
                "프록시",
                "하네스",
                "실패 유형",
                "에이전트 한도 (초)",
                "총 시간 (초)",
                "Diff",
            ],
            details,
            "unknown은 미확인입니다. 진단이 없거나 유효하지 않은 점수는 — 로 표시합니다. 로그 발췌는 로컬 상세에서 확인하세요.",
        )
    )
    return document(
        run.name,
        intro,
        "".join(parts),
        {
            "run": run.model_dump(
                mode="json",
                include={
                    "id",
                    "name",
                    "profile_mode",
                    "execution_mode",
                    "metrics_version",
                    "reanalysis_of",
                    "repeats",
                    "pin_single_model",
                    "guardrails",
                },
            ),
            "matrix": matrix.model_dump(mode="json"),
            "trial_count": len(trials),
        },
    )


def render_comparison_report(result: RunComparison) -> str:
    intro = f"<p>실행 {len(result.run_ids)}건 · 공통 과제 {result.common_tasks} / {result.union_tasks} · {esc(result.benchmark_id)}</p>"
    if result.changes:
        intro += f'<p class="warn">달라진 조건 · {esc(" · ".join(result.changes))}</p>'
    for msg in result.warnings:
        intro += f'<p class="warn">{esc(msg)}</p>'
    parts = []
    rows = [
        [
            f"R{point.position} · {esc(point.run_name)}<small>{esc(point.run_id)} · {esc(point.captured_at[:16])} UTC</small>",
            esc(point.target_name),
            esc(point.overall.model),
            esc(point.profile),
            esc(point.thinking or "기본"),
            adapter_html(point.adapter_snapshot),
            esc(point.provider_version),
            esc(", ".join(point.harness_versions) or None),
            esc(point.binary_digest[:12] if point.binary_digest else None),
            esc(point.config_digest[:12] if point.config_digest else None),
            esc(point.timeout_policy),
            esc(", ".join(point.networks)),
            pct(point.overall.pass_rate),
            pct(point.common.pass_rate if point.common else None),
        ]
        for point in result.points
    ]
    parts.append(
        table(
            "실행 순서와 조건",
            [
                "실행",
                "타깃",
                "모델",
                "프로필",
                "추론",
                "어댑터 계획",
                "등록 버전",
                "실행 버전",
                "ELF 지문",
                "설정 지문",
                "시간 정책",
                "네트워크",
                "전체 통과율",
                "공통 통과율",
            ],
            rows,
        )
    )
    parts.append(charts_html(trend_charts(result, bool(result.common_tasks))))
    for common in [True, False] if result.common_tasks else [False]:
        cells = []
        for p in result.points:
            c = p.common if common else p.overall
            if c:
                cells.append(c.model_copy(update={"target_name": f"R{p.position} · {p.target_name}"}))
        parts.append(comparison_table("공통 과제" if common else "전체 과제", cells))
        if not common:
            parts.append(coverage_table(cells))
            parts.append(efficiency_table(cells))
    pairs = [p.delta for p in result.points if p.delta]
    if pairs:
        parts.append(paired_table(pairs))
    return document("실행 간 비교", intro, "".join(parts), result.model_dump(mode="json"))
