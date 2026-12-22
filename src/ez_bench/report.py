"""Self-contained zero-CDN single-file HTML report generator for ez-bench runs."""

from __future__ import annotations

import html
import json

from ez_bench.models import ComparisonMatrix, RunRecord, TrialRecord


def render_static_html_report(
    run: RunRecord,
    matrix: ComparisonMatrix,
    trials: list[TrialRecord],
) -> str:
    """Produce a completely self-contained HTML report (zero external CDN requests)."""
    esc = html.escape

    overall_rows = []
    for c in matrix.overall_by_target:
        ci = f"[{c.wilson_low * 100:.1f}%, {c.wilson_high * 100:.1f}%]"
        ttft = (
            f"{c.avg_ttft_ms:.0f} ms<div class='sub'>p95 {c.p95_ttft_ms:.0f}ms</div>"
            if c.avg_ttft_ms is not None and c.p95_ttft_ms is not None
            else (f"{c.avg_ttft_ms:.0f} ms" if c.avg_ttft_ms is not None else "—")
        )
        tps = f"{c.avg_tokens_per_sec:.1f}" if c.avg_tokens_per_sec is not None else "—"
        tok_solved = f"{c.tokens_per_solved:,.0f}" if c.tokens_per_solved is not None else "—"
        overall_rows.append(
            f"<tr>"
            f"<td><strong>{esc(c.target_name)}</strong><div class='sub'>{esc(c.harness.value)} · {esc(c.model)}</div></td>"
            f"<td class='num'><strong>{c.pass_rate * 100:.1f}%</strong><div class='sub'>{c.passed_trials}/{c.evaluated_trials} {ci}</div></td>"
            f"<td class='num'>{c.mean_at_k * 100:.1f}%<div class='sub'>σ {c.task_std:.2f}</div></td>"
            f"<td class='num'>{c.avg_duration_sec:.1f}s<div class='sub'>p95 {c.p95_duration_sec:.1f}s</div></td>"
            f"<td class='num'>{ttft}</td>"
            f"<td class='num'>{tps}</td>"
            f"<td class='num'>{c.avg_system_prompt_bytes / 1024:.1f} KB</td>"
            f"<td class='num'>{c.avg_total_tokens:,.0f}<div class='sub'>{tok_solved} / solved</div></td>"
            f"<td class='num'>{c.tool_error_rate * 100:.1f}% / {c.edit_error_rate * 100:.1f}%</td>"
            f"<td class='num'>{c.infra_error_trials}</td>"
            f"</tr>"
        )

    cell_rows = []
    for c in matrix.cells:
        ci = f"[{c.wilson_low * 100:.1f}%, {c.wilson_high * 100:.1f}%]"
        cell_rows.append(
            f"<tr>"
            f"<td>{esc(c.benchmark_id)}</td>"
            f"<td>{esc(c.target_name)}</td>"
            f"<td class='num'><strong>{c.pass_rate * 100:.1f}%</strong> ({c.passed_trials}/{c.evaluated_trials}) {ci}</td>"
            f"<td class='num'>{c.avg_turns:.1f}</td>"
            f"<td class='num'>{c.avg_duration_sec:.1f}s</td>"
            f"<td class='num'>{c.infra_error_trials}</td>"
            f"</tr>"
        )

    pair_rows = []
    for p in matrix.pairwise:
        sig = "<span class='badge good'>p &lt; 0.05</span>" if p.significant_005 else "<span class='badge'>n.s.</span>"
        delta = f"{p.delta_pass_rate * 100:+.1f}%p<div class='sub'>95% Boot [{p.delta_ci_low * 100:+.1f}, {p.delta_ci_high * 100:+.1f}]%p</div>"
        pair_rows.append(
            f"<tr>"
            f"<td>{esc(p.benchmark_id)}</td>"
            f"<td>{esc(p.target_a)} vs {esc(p.target_b)}</td>"
            f"<td class='num'>{p.shared_tasks}</td>"
            f"<td class='num'>{delta}</td>"
            f"<td class='num'>{p.a_only_pass} / {p.b_only_pass}</td>"
            f"<td class='num'>{p.mcnemar_p_value:.4f} {sig}</td>"
            f"</tr>"
        )

    raw_json = json.dumps(
        {
            "run": run.model_dump(mode="json"),
            "matrix": matrix.model_dump(mode="json"),
            "trial_count": len(trials),
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline';" />
<title>ez-bench Report · {esc(run.name)}</title>
<style>
  :root {{ --bg:#0d1017; --card:#141925; --border:#252d3f; --fg:#e6edf7; --muted:#8e9ab2; --accent:#5ea2ff; --good:#38d39f; --warn:#f4b740; --bad:#f06565; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:28px; font:14px/1.55 system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background:var(--bg); color:var(--fg); }}
  h1 {{ margin:0 0 6px; font-size:22px; }}
  h2 {{ margin:24px 0 10px; font-size:16px; color:var(--accent); }}
  .meta {{ color:var(--muted); margin-bottom:20px; display:flex; flex-wrap:wrap; gap:14px; font-size:13px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:16px; overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:9px 10px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; text-transform:uppercase; letter-spacing:0.03em; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .sub {{ font-size:11px; color:var(--muted); margin-top:2px; }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:999px; font-size:11px; border:1px solid var(--border); color:var(--muted); }}
  .badge.good {{ border-color:var(--good); color:var(--good); }}
</style>
</head>
<body>
  <h1>ez-bench Report · {esc(run.name)}</h1>
  <div class="meta">
    <span>Run ID: <strong>{esc(run.id)}</strong></span>
    <span>Preset: <strong>{esc(run.preset)}</strong></span>
    <span>Profile: <strong>{esc(run.profile_mode.value)}</strong></span>
    <span>Single-Model Pin: <strong>{"ON" if run.pin_single_model else "OFF"}</strong></span>
    <span>Thinking: <strong>{esc(run.thinking_level or "default")}</strong></span>
    <span>Trials: <strong>{run.completed_trials}/{run.total_trials}</strong> (Pass {run.passed_trials} · Fail {run.failed_trials} · Infra {run.infra_error_trials})</span>
  </div>

  <div class="card">
    <h2>Overall Model × Harness Comparison</h2>
    <table>
      <thead>
        <tr>
          <th>Target (Harness · Model)</th>
          <th class="num">Pass Rate (Wilson 95% CI)</th>
          <th class="num">Mean@k</th>
          <th class="num">Avg Time</th>
          <th class="num">TTFT</th>
          <th class="num">tok/s</th>
          <th class="num">Harness Tax</th>
          <th class="num">Avg Tokens</th>
          <th class="num">Tool / Edit Err</th>
          <th class="num">Infra Err</th>
        </tr>
      </thead>
      <tbody>{"".join(overall_rows) or "<tr><td colspan='10'>No evaluated trials</td></tr>"}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Per-Benchmark Breakdown</h2>
    <table>
      <thead>
        <tr>
          <th>Benchmark</th>
          <th>Target</th>
          <th class="num">Pass Rate (95% CI)</th>
          <th class="num">Avg Turns</th>
          <th class="num">Avg Time</th>
          <th class="num">Infra Err</th>
        </tr>
      </thead>
      <tbody>{"".join(cell_rows) or "<tr><td colspan='6'>No data</td></tr>"}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Paired McNemar Significance Tests</h2>
    <table>
      <thead>
        <tr>
          <th>Scope</th>
          <th>Pair (A vs B)</th>
          <th class="num">Shared Tasks</th>
          <th class="num">Delta (A - B)</th>
          <th class="num">A-only / B-only</th>
          <th class="num">McNemar p-value</th>
        </tr>
      </thead>
      <tbody>{"".join(pair_rows) or "<tr><td colspan='6'>Need >= 2 targets on shared tasks</td></tr>"}</tbody>
    </table>
  </div>

  <script id="ez-bench-data" type="application/json">{raw_json}</script>
</body>
</html>
"""
