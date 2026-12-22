"""Deterministic stratified task sampling for reproducible Precision / Balanced / Deep tiers."""

from __future__ import annotations

import hashlib
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any


def read_task_metadata(task_dir: Path) -> dict[str, Any]:
    """Parse [metadata] from Harbor task.toml cleanly (stdlib tomllib)."""
    toml_path = task_dir / "task.toml"
    if not toml_path.is_file():
        return {}
    try:
        data = tomllib.loads(toml_path.read_text(encoding="utf-8", errors="replace"))
        meta = data.get("metadata")
        return dict(meta) if isinstance(meta, dict) else {}
    except Exception:
        return {}


def task_stratum_key(task_dir: Path) -> str:
    """Derive a stable stratification bucket (language / category / difficulty / repo prefix)."""
    meta = read_task_metadata(task_dir)
    lang = str(meta.get("language") or meta.get("lang") or "").strip().lower()
    cat = str(meta.get("category") or meta.get("domain") or "").strip().lower()
    diff = str(meta.get("difficulty") or "").strip().lower()
    repo = str(meta.get("repo") or "").strip().lower()

    if not lang and not repo:
        # Infer repo/language prefix from standard task IDs (e.g. django__django-1234, rust-clock)
        name = task_dir.name.lower()
        if "__" in name:
            repo = name.split("__", 1)[0]
        elif "-" in name:
            prefix = name.split("-", 1)[0]
            if prefix in ("python", "go", "rust", "java", "javascript", "typescript", "cpp", "c", "ruby", "php"):
                lang = prefix

    parts = [p for p in (lang or repo, cat, diff) if p]
    return "|".join(parts) if parts else "default"


def _stable_rank(seed: int, task_name: str) -> str:
    return hashlib.sha256(f"{seed}:{task_name}".encode()).hexdigest()


def stratified_sample_tasks(
    task_dirs: list[Path],
    limit: int | None,
    *,
    seed: int = 42,
) -> list[Path]:
    """Select up to `limit` tasks deterministically balanced across strata (round-robin)."""
    if limit is None or limit <= 0 or limit >= len(task_dirs):
        return sorted(task_dirs, key=lambda p: p.name)

    buckets: dict[str, list[Path]] = defaultdict(list)
    for tdir in task_dirs:
        buckets[task_stratum_key(tdir)].append(tdir)

    # Sort each bucket deterministically by salted hash so subset selection is reproducible & unbiased
    ordered_keys = sorted(buckets.keys())
    for k in ordered_keys:
        buckets[k].sort(key=lambda p: _stable_rank(seed, p.name))

    selected: list[Path] = []
    idx = 0
    while len(selected) < limit:
        added_any = False
        for k in ordered_keys:
            items = buckets[k]
            if idx < len(items):
                selected.append(items[idx])
                added_any = True
                if len(selected) >= limit:
                    break
        if not added_any:
            break
        idx += 1

    selected.sort(key=lambda p: p.name)
    return selected
