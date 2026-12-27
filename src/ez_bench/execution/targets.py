"""Resolve live connections once per run. The worker receives a frozen copy."""

from pathlib import Path

from ez_bench.adapters.native import binary_digest, prepare_native
from ez_bench.config import ez_code_disabled
from ez_bench.models import ExecutionMode, HarnessKind, RunCreateRequest, TargetSpec


def ensure_targets_enabled(targets: list[TargetSpec]) -> None:
    if ez_code_disabled() and any(
        t.ez_code_provider_id or t.id.startswith("ezcode:") or t.source.startswith("ez_code_")
        for t in targets
    ):
        raise ValueError("ez-code 연동이 비활성화되어 있습니다.")


def select_targets(req: RunCreateRequest, available: list[TargetSpec]) -> list[TargetSpec]:
    if req.execution_mode == ExecutionMode.EZ_CODE_DAEMON:
        raise ValueError("운영 ez-code는 읽기 전용입니다. 연결한 타깃을 Harbor에서 실행하세요.")
    if len(set(req.target_ids)) != len(req.target_ids):
        raise ValueError("중복된 타깃 ID입니다.")
    if (req.model_overrides.keys() | req.thinking_overrides.keys() | req.thinking_levels.keys()) - set(
        req.target_ids
    ):
        raise ValueError("선택하지 않은 타깃의 모델 설정입니다.")
    if req.guardrails.strict_metering and not req.guardrails.use_metering_proxy:
        raise ValueError("엄격 계측에는 프록시가 필요합니다.")
    selected = []
    catalog = {t.id: t for t in available}
    for tid in req.target_ids:
        base = catalog.get(tid)
        if not base:
            raise ValueError(f"Target not found: {tid}")
        ensure_targets_enabled([base])
        models = list(dict.fromkeys(req.model_overrides.get(tid) or [base.model]))
        levels = list(
            dict.fromkeys(
                req.thinking_levels.get(tid)
                or [req.thinking_overrides.get(tid) or req.thinking_level or base.thinking_level or "default"]
            )
        )
        for model in models:
            for level in levels:
                target = base.model_copy(deep=True)
                target.source_target_id = tid
                target.model = model
                target.thinking_level = None if level == "default" else level
                if target.harness == HarnessKind.OPENCODE and "#" in model:
                    variant = model.partition("#")[2]
                    if not variant or len(levels) > 1 or target.thinking_level not in (None, variant):
                        raise ValueError(f"{tid}: 모델 ID에 고정된 추론 강도와 선택한 강도를 확인하세요.")
                    target.thinking_level = variant
                target.profile_mode = req.profile_mode
                target.pin_single_model = req.pin_single_model
                if len(models) > 1 or len(levels) > 1:
                    suffix = f"#{level}" if len(levels) > 1 else ""
                    target.id = f"{tid}@{model}{suffix}"
                    target.name = f"{base.name} · {model}{suffix}"
                if req.execution_mode == ExecutionMode.HARBOR_OFFLINE:
                    if not model.strip() or model == "default":
                        raise ValueError(f"{tid}: 모델을 명시적으로 선택하세요.")
                    if target.ez_code_provider_id and not target.linked:
                        raise ValueError(f"{tid}: 연결한 ez-code Provider를 찾을 수 없습니다.")
                    if target.catalog_state == "ready" and model not in target.available_models:
                        raise ValueError(f"{tid}: ez-code 카탈로그에서 선택한 모델을 찾을 수 없습니다.")
                    options = target.variants.get(model)
                    if options is not None and target.thinking_level and target.thinking_level not in options:
                        raise ValueError(f"{tid}: 이 모델의 추론 단계를 확인하세요.")
                    binary = Path(target.executable)
                    if not binary.is_file():
                        raise ValueError(f"{tid}: 하네스 실행 파일이 없습니다.")
                    with binary.open("rb") as f:
                        if f.read(4) != b"\x7fELF":
                            raise ValueError(f"{tid}: Docker용 Linux ELF 실행 파일이 필요합니다.")
                    target.binary_digest = binary_digest(target)
                    profile = prepare_native(target, req.profile_mode)
                    target.config_digest = profile.digest
                    target.proxy_ready = bool(profile.upstream)
                    if req.guardrails.strict_metering and not target.proxy_ready:
                        raise ValueError(f"{tid}: 엄격 계측에 필요한 Provider 경로가 없습니다.")
                # Store the chosen model's options, not an unbounded catalog for every copy.
                target.available_models = [model]
                target.variants = {model: target.variants[model]} if model in target.variants else {}
                selected.append(target)
    if len({t.id for t in selected}) != len(selected):
        raise ValueError("모델 조합의 타깃 ID가 겹칩니다.")
    return selected
