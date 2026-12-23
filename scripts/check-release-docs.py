#!/usr/bin/env python3
"""Verify release version consistency, docs links, and zero-CDN invariants."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXTERNAL_CDN_RE = re.compile(
    r"""(?:src|href)\s*=\s*["']https?://[^"']+["']""",
    re.IGNORECASE,
)


def fail(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)


def check_versions() -> list[str]:
    errors: list[str] = []
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    py_ver = str(pyproject["project"]["version"])
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = [p["version"] for p in lock["package"] if p["name"] == pyproject["project"]["name"]]
    if versions != [py_ver]:
        errors.append(f"Version mismatch: pyproject.toml={py_ver} vs uv.lock={versions}")

    init_text = (ROOT / "src" / "ez_bench" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    init_ver = m.group(1) if m else ""

    web_pkg = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    web_ver = str(web_pkg.get("version") or "")

    if init_ver != py_ver:
        errors.append(f"Version mismatch: pyproject.toml={py_ver} vs __init__.py={init_ver}")
    if web_ver != py_ver:
        errors.append(f"Version mismatch: pyproject.toml={py_ver} vs web/package.json={web_ver}")

    rel_note = ROOT / "release-notes" / f"v{py_ver}.md"
    if not rel_note.is_file() or rel_note.stat().st_size == 0:
        errors.append(f"Missing or empty release notes file: {rel_note.relative_to(ROOT)}")
    elif rel_note.read_text(encoding="utf-8").splitlines()[0] != f"# ez-bench v{py_ver}":
        errors.append(f"Incorrect release notes heading for v{py_ver}")

    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    if f"v{py_ver}" not in roadmap:
        errors.append(f"ROADMAP.md does not mention current version v{py_ver}")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    if f"(release-notes/v{py_ver}.md)" not in readme:
        errors.append(f"README.md does not link release notes for v{py_ver}")
    for name in ("README.md", "docs/deployment.md"):
        path = ROOT / name
        if not path.is_file() or f"ez_bench-{py_ver}-py3-none-any.whl" not in path.read_text(
            encoding="utf-8"
        ):
            errors.append(f"Incorrect or missing wheel name in {name}")

    return errors


def check_required_files() -> list[str]:
    required = [
        "README.md",
        "AGENTS.md",
        "ROADMAP.md",
        "LICENSE",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "Makefile",
        "docs/architecture.md",
        "docs/benchmarks.md",
        "docs/deployment.md",
        "docs/results-v1.md",
        "docs/usage-launch.md",
        "docs/adapter-evidence.md",
        "examples/targets.example.yaml",
    ]
    errors: list[str] = []
    for rel in required:
        if not (ROOT / rel).is_file():
            errors.append(f"Missing required repository file: {rel}")
    return errors


def check_markdown_links() -> list[str]:
    errors: list[str] = []
    md_files = [
        ROOT / "README.md",
        ROOT / "ROADMAP.md",
        ROOT / "AGENTS.md",
        ROOT / "CONTRIBUTING.md",
        ROOT / "SECURITY.md",
        *(ROOT / "docs").glob("*.md"),
        *(ROOT / "release-notes").glob("*.md"),
    ]
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    for md in md_files:
        if not md.is_file():
            continue
        text = md.read_text(encoding="utf-8")
        # Strip fenced code blocks before scanning links
        stripped = re.sub(r"```.*?```", "", text, flags=re.S)
        for target in link_re.findall(stripped):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0].strip()
            if not path_part:
                continue
            resolved = (md.parent / path_part).resolve()
            if not resolved.exists():
                errors.append(f"Broken relative link in {md.relative_to(ROOT)}: {target}")
    return errors


def check_zero_cdn() -> list[str]:
    errors: list[str] = []
    targets = [ROOT / "web" / "index.html", ROOT / "src" / "ez_bench" / "report.py"]
    dist_index = ROOT / "web" / "dist" / "index.html"
    if dist_index.is_file():
        targets.append(dist_index)
    for f in targets:
        if not f.is_file():
            continue
        content = f.read_text(encoding="utf-8", errors="replace")
        for hit in EXTERNAL_CDN_RE.findall(content):
            errors.append(f"External CDN asset reference forbidden in {f.relative_to(ROOT)}: {hit}")
    return errors


def main() -> int:
    errors: list[str] = []
    errors.extend(check_required_files())
    errors.extend(check_versions())
    errors.extend(check_markdown_links())
    errors.extend(check_zero_cdn())
    if errors:
        for e in errors:
            fail(e)
        return 1
    print("check-release-docs: OK (versions, links, required docs, and zero-CDN verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
