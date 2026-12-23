"""Explicit navigation hints, stored only in the local ez-bench configuration."""

import fcntl
import json
import tempfile
from pathlib import Path

from ez_bench.config import BenchPaths
from ez_bench.models import TargetSpec
from ez_bench.redaction import redact_text


def _identifier(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or not value.isprintable()
        or value != redact_text(value)
        or "://" in value
        or value.startswith(("/", "~"))
        or "[REDACTED" in value
    ):
        raise ValueError("Provider 또는 타깃 ID를 확인하세요.")
    return value


def mappings(paths: BenchPaths) -> list[dict]:
    path = paths.config_dir / "provider-mappings.json"
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text("utf-8"))
        if not isinstance(rows, list):
            raise ValueError
        return [
            {"provider_id": _identifier(r["provider_id"]), "target_id": _identifier(r["target_id"])}
            for r in rows
        ]
    except (TypeError, ValueError, KeyError, OSError) as exc:
        raise ValueError("로컬 Provider 매핑 파일을 확인하세요.") from exc


def change_mapping(
    paths: BenchPaths,
    provider_id: str,
    target_id: str | None = None,
    *,
    targets: list[TargetSpec] | None = None,
) -> list[dict]:
    """None removes a mapping. Never overwrite an existing hint implicitly."""
    provider_id = _identifier(provider_id)
    if target_id is not None:
        target_id = _identifier(target_id)
        choices = targets or []
        if any(t.id == "ezcode:" + provider_id for t in choices):
            raise ValueError("현재 Provider ID는 직접 연결됩니다.")
        if not any(
            t.id == target_id and t.catalog_state not in ("unavailable", "error", "ambiguous")
            for t in choices
        ):
            raise ValueError("사용 가능한 타깃을 선택하세요.")
    base = paths.config_dir
    base.mkdir(parents=True, exist_ok=True)
    with (base / "provider-mappings.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = mappings(paths)
        kept = [r for r in current if r["provider_id"] != provider_id]
        if target_id is not None:
            if len(kept) != len(current):
                raise ValueError("이미 등록한 매핑을 먼저 해제하세요.")
            kept.append({"provider_id": provider_id, "target_id": target_id})
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=base, delete=False) as out:
            json.dump(kept, out, ensure_ascii=False, indent=2)
        Path(out.name).replace(base / "provider-mappings.json")
    return kept
