"""One set of local vector primitives for the browser and self-contained HTML."""

from __future__ import annotations

import math
import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from html import escape
from typing import Literal

from ez_bench.analysis.compare import RunComparison
from ez_bench.models import CellStats
from ez_bench.redaction import redact_text

COLORS = ("blue", "green", "purple", "amber", "red", "teal", "pink", "ochre")
LABELS = {
    "model_test_fail": "채점 실패",
    "model_timeout": "시간 초과",
    "model_edit_error": "편집 실패",
    "model_tool_error": "도구 실패",
    "model_runtime_error": "실행 오류",
    "model_loop": "반복 루프",
    "infra_rate_limit": "요청 제한",
    "infra_upstream": "업스트림",
    "infra_auth": "인증",
    "infra_proxy": "프록시",
    "infra_container": "컨테이너",
    "infra_verifier": "채점기",
    "infra_unknown": "기타 인프라",
}
WIDTH = 480
LEFT = 124
RIGHT = 394


def palette(cells: list[CellStats]) -> list[str]:
    base = {"opencode": "blue", "pi": "green", "omp": "purple"}
    used = set()
    colors = []
    for c in cells:
        default = base.get(c.harness)
        if not default or default in used:
            default = next(
                (color for color in COLORS[3:] + COLORS[:3] if color not in used),
                COLORS[len(colors) % len(COLORS)],
            )
        colors.append(default)
        used.add(default)
    return colors


def scale(maximum: float) -> float:
    step = max(maximum * 1.08, 1.0) / 4
    unit = 10 ** math.floor(math.log10(step))
    return math.ceil(step / unit) * 4 * unit


def short(label: str, limit: int = 17) -> str:
    text = redact_text(label).replace("\n", " ")
    width = 0
    for i, ch in enumerate(text):
        width += 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if width > limit:
            return text[: max(0, i - 1)] + "…"
    return text


def fmt(x: float | None, digits: int = 1) -> str:
    if x is None:
        return "—"
    if abs(x) >= 1e6:
        return f"{x / 1e6:.1f}M"
    if abs(x) >= 1e4:
        return f"{x / 1e3:.1f}k"
    return f"{x:,.{digits}f}"


@dataclass
class Shape:
    kind: Literal["line", "circle", "rect", "text"]
    coords: list[float]
    color: str
    size: float = 1
    content: str = ""
    anchor: str = "start"
    title: str = ""


@dataclass
class Chart:
    id: str
    title: str
    note: str
    height: int = 220
    width: int = WIDTH
    items: list[Shape] = field(default_factory=list)
    legend: list[tuple[str, str]] = field(default_factory=list)

    def label(self, x, y, text, anchor="start", color="dim", size=13, title=""):
        self.items.append(Shape("text", [x, y], color, size, str(text), anchor, title))

    def line(self, x, y, x2, y2, color="line", size=1):
        self.items.append(Shape("line", [x, y, x2, y2], color, size))

    def bar(self, x, y, width, height, color, title="", radius=4):
        if width > 0:
            self.items.append(Shape("rect", [x, y, width, height], color, radius, title=title))

    def dot(self, x, y, color, title, radius=5):
        self.items.append(Shape("circle", [x, y], color, radius, title=title))

    def dump(self) -> dict:
        return asdict(self)

    def svg(self) -> str:
        # The engine controls all shape names and attribute values. User labels are text only.
        parts = [
            f'<svg class="plot" viewBox="0 0 {self.width} {self.height}" role="img" aria-label="{escape(self.title)}"><title>{escape(self.title)}</title>'
        ]
        for item in self.items:
            attrs = {
                "line": ["x1", "y1", "x2", "y2"],
                "circle": ["cx", "cy"],
                "text": ["x", "y"],
                "rect": ["x", "y", "width", "height"],
            }[item.kind]
            pos = " ".join(f'{a}="{v:.2f}"' for a, v in zip(attrs, item.coords, strict=True))
            color = f"var(--{item.color})"
            style = {
                "text": f'font-size="{item.size}" text-anchor="{item.anchor}" fill="{color}"',
                "line": f'stroke="{color}" stroke-width="{item.size}" stroke-linecap="round"',
                "circle": f'r="{item.size}" fill="{color}"',
                "rect": f'rx="{item.size}" fill="{color}"',
            }[item.kind]
            title = f"<title>{escape(redact_text(item.title))}</title>" if item.title else ""
            parts.append(
                f"<{item.kind} {pos} {style}>{title}{escape(redact_text(item.content))}</{item.kind}>"
            )
        return "".join(parts) + "</svg>"


def forest(cells: list[CellStats]) -> Chart:
    palette_colors = palette(cells)
    chart = Chart(
        "forest",
        "통과율과 95% 신뢰구간",
        "원은 통과율, 양 끝은 Wilson 구간입니다. 인프라 오류는 분모에서 제외합니다.",
        max(155, len(cells) * 52 + 47),
    )
    for step in range(5):
        x = LEFT + (RIGHT - LEFT) * step / 4
        chart.line(x, 26, x, chart.height - 6)
        chart.label(x, 16, f"{step * 25}%", "middle", "muted", 12)
    for i, c in enumerate(cells):
        y = 51 + i * 52
        chart.label(0, y - 1, short(c.target_name, 15), color="text", title=c.target_name)
        chart.label(0, y + 15, f"{c.passed_trials} / {c.evaluated_trials}", color="muted", size=12)
        if c.pass_rate is None or c.wilson_low is None or c.wilson_high is None:
            chart.label(WIDTH - 2, y + 4, "—", "end")
            continue
        lo, mid, hi = (LEFT + (RIGHT - LEFT) * v for v in (c.wilson_low, c.pass_rate, c.wilson_high))
        chart.line(lo, y, hi, y, palette_colors[i], 3)
        for x in (lo, hi):
            chart.line(x, y - 6, x, y + 6, palette_colors[i], 2)
        chart.dot(mid, y, "card", "", 9)
        chart.dot(
            mid,
            y,
            palette_colors[i],
            f"{c.target_name} · {c.pass_rate:.1%} ({c.wilson_low:.1%}–{c.wilson_high:.1%})",
            6,
        )
        chart.label(WIDTH - 2, y - 1, f"{c.pass_rate:.1%}", "end", "text", 15)
        chart.label(
            WIDTH - 2, y + 15, f"{100 * c.wilson_low:.0f}–{100 * c.wilson_high:.0f}%", "end", "muted", 11
        )
    return chart


def _axes(chart: Chart, top: float, *, percent_axis: bool):
    for i in range(5):
        y = chart.height - 30 - (chart.height - 50) * i / 4
        chart.line(63, y, chart.width - 20, y)
        chart.label(
            54,
            y + 4,
            f"{i * 25}%" if percent_axis else fmt(top * i / 4, 0 if top >= 10 else 1),
            "end",
            "muted",
            12,
        )


def scatter(cells: list[CellStats], by_time: bool) -> Chart:
    palette_colors = palette(cells)
    metric = "avg_duration_sec" if by_time else "tokens_per_solved"
    axis = "평균 시간 (초)" if by_time else "해결당 토큰"
    chart = Chart(
        "time" if by_time else "solved",
        "효율성 파레토",
        f"가로축은 {axis}, 세로축은 통과율입니다. 왼쪽 위일수록 효율적입니다.",
    )
    points = [
        (getattr(c, metric), c.pass_rate, i, c.target_name)
        for i, c in enumerate(cells)
        if c.pass_rate is not None and getattr(c, metric) is not None
    ]
    if not points:
        chart.label(WIDTH / 2, chart.height / 2, "비교할 수 있는 표본이 없습니다.", "middle")
        return chart
    peak = scale(max(x for x, *_ in points))
    _axes(chart, 1, percent_axis=True)
    for step in range(5):
        chart.label(
            63 + (WIDTH - 83) * step / 4,
            chart.height - 6,
            fmt(peak * step / 4, 0 if peak > 10 else 1),
            "middle",
            "muted",
            12,
        )
    best = -1
    prev = None
    for value, rate, _i, _label in sorted(points, key=lambda p: (p[0], -p[1])):
        x = 63 + value / peak * (WIDTH - 83)
        y = chart.height - 30 - (chart.height - 50) * rate
        if rate > best:
            if prev:
                chart.line(*prev, x, y, "green", 1.6)
            prev = (x, y)
            best = rate
    # A shared coordinate is recorded once with all coincident series in the legend.
    grouped = defaultdict(list)
    for value, rate, i, label in points:
        chart.legend.append((palette_colors[i], f"{label} · {fmt(value)} / {rate:.1%}"))
        grouped[(value, rate)].append((i, label))
    for (value, rate), group in grouped.items():
        x = 63 + value / peak * (WIDTH - 83)
        y = chart.height - 30 - (chart.height - 50) * rate
        for step, (i, label) in enumerate(group[:4]):
            chart.dot(
                x,
                y,
                palette_colors[i],
                f"{label} · {value:,.1f}, {rate:.1%}",
                7 + 2 * (min(4, len(group)) - 1 - step),
            )
    return chart


def bars(cells: list[CellStats], metric: str) -> Chart:
    palette_colors = palette(cells)
    labels = {
        "tax": (
            "하네스 세금",
            "생성 요청당 시스템 프롬프트와 도구 정의의 평균 크기입니다. 1 KB = 1,024바이트입니다.",
        ),
        "usage": ("평균 토큰", "입력과 출력, 캐시 읽기·쓰기를 구분합니다. 추론 토큰은 출력에 포함됩니다."),
        "tools": (
            "도구·편집 오류율",
            "각 도구와 편집 호출 수를 분모로 사용합니다. 호출이 없으면 — 로 표시합니다.",
        ),
        "failures": ("실패 유형", "모델·하네스 실패와 인프라 오류를 원인별로 합산합니다."),
    }
    step = 54 if metric == "tools" else 42
    chart = Chart(metric, *labels[metric], height=max(120, len(cells) * step + 20))
    names = sorted(
        {key for cell in cells for key in cell.failure_breakdown}, key=lambda k: (k.startswith("infra_"), k)
    )
    colors = ("red", "purple", "pink", "ochre", "teal", "blue", "amber", "green")
    if metric == "failures":
        chart.legend = [(colors[i % len(colors)], LABELS.get(cat, cat)) for i, cat in enumerate(names)]
    if metric == "tools":
        chart.legend = [("blue", "도구"), ("purple", "편집")]
    if metric == "usage":
        chart.legend = [("blue", "입력"), ("green", "출력"), ("purple", "캐시 읽기"), ("amber", "캐시 쓰기")]
    rows = []
    for c in cells:
        if metric == "tax":
            row = [c.avg_system_prompt_bytes / 1024 if c.avg_system_prompt_bytes is not None else None]
        elif metric == "usage":
            row = [c.avg_input_tokens, c.avg_output_tokens, c.avg_cached_tokens, c.avg_cache_write_tokens]
        elif metric == "tools":
            row = [c.tool_error_rate, c.edit_error_rate]
        else:
            row = [c.failure_breakdown.get(key, 0) for key in names]
        rows.append(row)
    peak = 1 if metric == "tools" else max(1, *[sum(v or 0 for v in row) for row in rows]) if rows else 1
    for i, (row, c) in enumerate(zip(rows, cells, strict=True)):
        y = step * i + step / 2 + 8
        chart.label(0, y + 4, short(c.target_name, 15), color="text", title=c.target_name)
        if metric == "tools":
            for j, v in enumerate(row):
                center = y - 10 + 20 * j
                chart.bar(LEFT, center - 4, RIGHT - LEFT, 8, "line")
                if v is not None:
                    chart.bar(
                        LEFT, center - 4, max(1 if v > 0 else 0, (RIGHT - LEFT) * v), 8, chart.legend[j][0]
                    )
                chart.label(WIDTH - 2, center + 4, "—" if v is None else f"{v:.1%}", "end", "text")
            continue
        chart.bar(LEFT, y - 6, RIGHT - LEFT, 12, "line")
        if row and all(v is None for v in row):
            chart.label(WIDTH - 2, y + 4, "—", "end")
            continue
        total = sum(v or 0 for v in row)
        x = LEFT
        for idx, v in enumerate(row):
            if v is None or v <= 0:
                continue
            color, name = chart.legend[idx] if chart.legend else (palette_colors[i], c.target_name)
            width = (RIGHT - LEFT) * v / peak
            chart.bar(x, y - 6, width, 12, color, f"{name} · {v:,.1f}", 0 if len(row) > 1 else 4)
            x += width
        label = fmt(total, 0 if metric != "tax" else 1) + (" KB" if metric == "tax" else "")
        chart.label(WIDTH - 2, y + 4, label, "end", "text")
    return chart


def summary_charts(cells: list[CellStats]) -> list[Chart]:
    if not cells:
        return []
    return [
        forest(cells),
        scatter(cells, True),
        scatter(cells, False),
        *[bars(cells, key) for key in ("tax", "usage", "tools", "failures")],
    ]


TRENDS = {
    "pass_rate": ("통과율", "%"),
    "avg_duration_sec": ("평균 시간", "초"),
    "avg_ttft_ms": ("평균 TTFT", "ms"),
    "avg_tokens_per_sec": ("생성 속도", "tok/s"),
    "tokens_per_solved": ("해결당 토큰", "토큰"),
    "avg_system_prompt_bytes": ("하네스 세금", "KB"),
}


def trend_charts(result: RunComparison, common: bool) -> list[Chart]:
    series = list(dict.fromkeys(p.series for p in result.points))
    palette_colors = palette([next(p.overall for p in result.points if p.series == key) for key in series])
    charts = []
    for metric, (label, unit) in TRENDS.items():
        chart = Chart(
            metric,
            label + " 추이",
            f"실행 시작 순서 · {unit} · " + ("공통 과제" if common else "각 실행의 전체 과제"),
            width=max(520, len(result.run_ids) * 58 + 76),
        )
        groups = defaultdict(list)
        for p in result.points:
            value = getattr(p.common if common else p.overall, metric, None)
            if value is not None:
                if metric == "avg_system_prompt_bytes":
                    value /= 1024
                groups[p.series].append((p.position, value, p.target_name))
        if not groups:
            chart.label(chart.width / 2, chart.height / 2, "비교할 수 있는 표본이 없습니다.", "middle")
            charts.append(chart)
            continue
        percent = metric == "pass_rate"
        peak = 1 if percent else scale(max(value for values in groups.values() for _, value, _ in values))
        _axes(chart, peak, percent_axis=percent)
        stride = (chart.width - 90) / (len(result.run_ids) - 1)
        for i in range(len(result.run_ids)):
            chart.label(63 + i * stride, chart.height - 5, f"R{i + 1}", "middle", "muted", 12)
        for key, values in groups.items():
            color = palette_colors[series.index(key)]
            chart.legend.append((color, key))
            prev = None
            for position, value, target in values:
                x = 63 + (position - 1) * stride
                y = chart.height - 30 - (chart.height - 50) * value / peak
                if prev and position == prev[2] + 1:
                    chart.line(prev[0], prev[1], x, y, color, 2)
                chart.dot(
                    x,
                    y,
                    color,
                    f"R{position} · {target} · " + (f"{value:.1%}" if percent else fmt(value) + " " + unit),
                    5,
                )
                prev = (x, y, position)
        charts.append(chart)
    return charts
