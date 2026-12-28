"""Portable local experiment requests. Only target IDs and user choices go in a template."""

import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from ez_bench.config import BenchPaths
from ez_bench.errors import BadRequestError, NotFoundError
from ez_bench.models import HarnessKind, RunCreateRequest
from ez_bench.redaction import redact_obj, redact_text
from ez_bench.storage import BenchStore


def recipe(store: BenchStore, rid: str) -> RunCreateRequest:
    source = store.get_run(rid)
    if not source:
        raise NotFoundError("원본 실행을 찾을 수 없습니다.")
    if not source.targets_snapshot or source.diagnostic_of or source.reanalysis_of:
        raise BadRequestError("원본 실행의 설정에서 복제하세요.")
    models: dict[str, list[str]] = {}
    levels: dict[str, list[str]] = {}
    for target in source.targets_snapshot:
        key = target.source_target_id or target.id
        choices = models.setdefault(key, [])
        if target.model not in choices:
            choices.append(target.model)
        # OpenCode already encodes the variant in these IDs. Adding it to the
        # shared levels would multiply each model by every pinned variant.
        if target.harness == HarnessKind.OPENCODE and "#" in target.model:
            continue
        strength = target.thinking_level or source.thinking_level or "default"
        if strength not in levels.setdefault(key, []):
            levels[key].append(strength)
    return RunCreateRequest(
        source_run_id=rid,
        name=source.name + " · 복제",
        preset="custom",
        benchmarks=source.benchmarks,
        seed=source.seed if source.seed is not None else 42,
        target_ids=list(models),
        model_overrides=models,
        thinking_levels={key: levels.get(key, ["default"]) for key in models},
        repeats=source.repeats,
        guardrails=source.guardrails,
        execution_mode=source.execution_mode,
        profile_mode=source.profile_mode,
        pin_single_model=source.pin_single_model,
        environment_notes=source.environment_notes,
    )


def source_tasks(store: BenchStore, req: RunCreateRequest):
    if not req.source_run_id:
        return {}
    origin = store.get_run(req.source_run_id)
    if not origin or origin.diagnostic_of or origin.reanalysis_of:
        raise BadRequestError("복제할 원본 실행을 확인하세요.")
    rows = store.list_trials(origin.id, include_blobs=False)
    selected = {}
    for row in sorted(rows, key=lambda t: t.plan_index if t.plan_index is not None else -1):
        if req.benchmarks and row.benchmark_id not in req.benchmarks:
            continue
        if req.task_ids and row.task_id not in req.task_ids:
            continue
        selected.setdefault((row.benchmark_id, row.task_id), row)
    if set(req.benchmarks) - set(origin.benchmarks):
        raise BadRequestError("원본 실행에 없는 벤치마크입니다.")
    if not selected or set(req.task_ids) - {key[1] for key in selected}:
        raise BadRequestError("원본 실행에 선택한 과제가 없습니다.")
    if req.max_tasks_per_benchmark is not None:
        raise BadRequestError("원본 과제를 복제할 때 최대 과제 수 대신 과제 ID를 선택하세요.")
    return selected


def _path(paths: BenchPaths, name: str) -> Path:
    if not re.fullmatch(r"[\w-][\w .-]{0,79}", name) or name != redact_text(name):
        raise BadRequestError("템플릿 이름은 문자와 숫자, 공백, -, _, . 을 사용하세요.")
    return paths.config_dir / "templates" / (name + ".yaml")


def template_names(paths: BenchPaths) -> list[str]:
    return sorted(p.stem for p in (paths.config_dir / "templates").glob("*.yaml") if p.is_file())


def load_template(paths: BenchPaths, name: str) -> RunCreateRequest:
    path = _path(paths, name)
    if not path.is_file():
        raise NotFoundError("저장된 템플릿을 찾을 수 없습니다.")
    try:
        return RunCreateRequest.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (ValueError, yaml.YAMLError) as exc:
        raise BadRequestError("템플릿 구성을 확인하세요.") from exc


def save_template(paths: BenchPaths, name: str, req: RunCreateRequest) -> None:
    path = _path(paths, name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = redact_obj(req.model_dump(mode="json", exclude={"preview_digest"}))
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as out:
        tmp = Path(out.name)
        try:
            yaml.safe_dump(payload, out, allow_unicode=True, sort_keys=False)
            out.flush()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def delete_template(paths: BenchPaths, name: str) -> None:
    path = _path(paths, name)
    if not path.is_file():
        raise NotFoundError("저장된 템플릿을 찾을 수 없습니다.")
    path.unlink()
