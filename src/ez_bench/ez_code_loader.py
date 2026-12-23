"""Hybrid target discovery: ez-code providers.json (static) + live Daemon API + targets.yaml."""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ez_bench.adapters.native import native_models
from ez_bench.config import (
    BenchPaths,
    ez_code_disabled,
    resolve_ez_code_instance_root,
)
from ez_bench.integrations.ez_code.client import PATH_KEYS, EzCodeClient
from ez_bench.models import HarnessKind, ProfileMode, TargetSpec, utc_now_iso
from ez_bench.redaction import redact_obj

USER_VAR_RE = re.compile(r"\$USER\b|\$\{USER\}")
GLIBC_RE = re.compile(r"GLIBC_(\d+)\.(\d+)")


def _expand_user_var(value: str) -> str:
    if "$" not in value:
        return value
    return USER_VAR_RE.sub(getpass.getuser(), value)


def _protocol_to_harness(protocol: str | None, executable: str = "") -> HarnessKind:
    proto = (protocol or "").strip().lower()
    if proto in ("", "v2", "opencode-v2"):
        return HarnessKind.OPENCODE
    if proto == "pi-rpc":
        return HarnessKind.PI
    if proto == "omp-acp":
        return HarnessKind.OMP
    base = Path(executable).name.lower()
    if "omp" in base:
        return HarnessKind.OMP
    if base == "pi" or "pi-" in base:
        return HarnessKind.PI
    if "opencode" in base:
        return HarnessKind.OPENCODE
    if "codex" in base:
        return HarnessKind.CODEX
    if "claude" in base:
        return HarnessKind.CLAUDE
    return HarnessKind.CUSTOM


def inspect_binary_glibc_max(executable: str) -> tuple[bool, str | None]:
    """Check whether executable exists and its highest required GLIBC symbol version."""
    if not executable:
        return False, None
    resolved = shutil.which(executable) if not os.path.isabs(executable) else executable
    if not resolved or not Path(resolved).is_file():
        return False, None
    real = str(Path(resolved).resolve())
    stat = Path(real).stat()
    return _inspect_binary(real, stat.st_size, stat.st_mtime_ns)


@lru_cache(maxsize=64)
def _inspect_binary(real: str, size: int, modified_ns: int) -> tuple[bool, str | None]:
    readelf = shutil.which("readelf")
    if not readelf:
        return True, None
    try:
        proc = subprocess.run(
            [readelf, "-V", real],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        matches = [(int(m.group(1)), int(m.group(2))) for m in GLIBC_RE.finditer(proc.stdout)]
        if not matches:
            return True, None
        major, minor = max(matches)
        return True, f"GLIBC_{major}.{minor}"
    except Exception:
        return True, None


def _build_safe_probe_env(
    env_paths: dict[str, str],
    allow_env: list[str],
    tmp_dir: str,
) -> dict[str, str]:
    """Build allowlisted environment for read-only CLI model probing (never mutates user profiles)."""
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "TMPDIR": tmp_dir,
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
    }
    # Model probes must never write to a real user's HOME, XDG, or agent dirs.
    env["OPENCODE_DISABLE_MODELS_FETCH"] = "1"
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "PI_CODING_AGENT_DIR",
    ):
        env[key] = str(Path(tmp_dir) / key)
    for key in allow_env:
        if key in os.environ and key not in env and key.endswith(("_API_KEY", "_TOKEN")):
            env[key] = os.environ[key]
    return env


def probe_harness_models(
    harness: HarnessKind,
    executable: str,
    *,
    env_paths: dict[str, str] | None = None,
    allow_env: list[str] | None = None,
    timeout_sec: float = 6.0,
) -> list[str]:
    """Read-only probe of available models from opencode/pi/omp CLIs."""
    resolved = shutil.which(executable) if executable and not os.path.isabs(executable) else executable
    if not resolved or not Path(resolved).is_file():
        return []

    cmd: list[str] | None = None
    if harness == HarnessKind.OPENCODE:
        cmd = [resolved, "models"]
    elif harness == HarnessKind.PI:
        cmd = [resolved, "--list-models"]
    elif harness == HarnessKind.OMP:
        # OMP shares pi's model listing flag in many builds; fail gracefully if unsupported
        cmd = [resolved, "--list-models"]
    if cmd is None:
        return []

    with tempfile.TemporaryDirectory(prefix="ez-bench-probe-") as tmp:
        env = _build_safe_probe_env(env_paths or {}, allow_env or [], tmp)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
                timeout=timeout_sec,
                check=False,
            )
        except Exception:
            return []

    if proc.returncode != 0:
        return []

    models: list[str] = []
    seen: set[str] = set()
    for line in proc.stdout.splitlines():
        s = line.strip()
        if not s or s.startswith(("Warning:", "provider", "---", "Usage:", "Error:")):
            continue
        # Formats: "provider/model" OR tabular "provider   model_id   ..."
        token = s.split()[0]
        parts = s.split()
        if "/" in token and not token.startswith("/"):
            cand = s
        elif len(parts) >= 2 and not parts[0].startswith("-"):
            cand = f"{parts[0]}/{parts[1]}"
        else:
            continue
        if cand not in seen:
            seen.add(cand)
            models.append(cand)
    return models[:200]


def _provider_target(item: dict, previous: TargetSpec | None = None) -> TargetSpec | None:
    fields = {k.lower(): v for k, v in item.items()}
    pid = str(fields.get("id") or "")
    if not pid.strip():
        return None
    proto = str(fields.get("protocol") or (previous.provider_protocol if previous else "") or "")
    exe = str(fields.get("executable") or (previous.executable if previous else "") or "")
    harness = _protocol_to_harness(proto, exe)
    if proto.lower() == "v1":
        return None
    exe = exe or shutil.which(harness.value) or ""
    management = str(fields.get("management") or (previous.management if previous else "") or "external")
    paths = {
        str(k): _expand_user_var(v)
        for k, v in (fields.get("env") or {}).items()
        if k in PATH_KEYS and isinstance(v, str) and v
    }
    if not paths and previous:
        paths = previous.env_paths
    profile = fields.get("profile")
    native = fields.get("nativeconfig")
    if profile:
        root = Path(_expand_user_var(profile)).expanduser()
        if native and not Path(native).is_absolute():
            native = str(root / "config" / native)
        if harness in (HarnessKind.PI, HarnessKind.OMP):
            default = ".pi" if harness == HarnessKind.PI else ".omp"
            if paths.get("PI_CODING_AGENT_DIR"):
                root = Path(paths["PI_CODING_AGENT_DIR"])
            elif paths.get("HOME") and (management != "external" or root == Path.home() / default / "agent"):
                root = Path(paths["HOME"]) / default / "agent"
            elif management != "external":
                root = root / "agent"
        profile = str(root)
    elif previous:
        profile = previous.profile_dir
    models = []
    for model in fields.get("models") or []:
        if isinstance(model, str):
            models.append(model)
        elif isinstance(model, dict) and model.get("id"):
            prefix = model.get("providerID") or model.get("provider")
            models.append(f"{prefix}/{model['id']}" if prefix else model["id"])
    exists, libc = inspect_binary_glibc_max(exe)
    default = fields.get("defaultmodel")
    target = TargetSpec(
        id=f"ezcode:{pid}",
        name=f"{fields.get('name') or pid} ({harness.value})",
        harness=harness,
        executable=exe,
        provider_protocol=proto,
        ez_code_provider_id=pid,
        provider_version=fields.get("version") or (previous.provider_version if previous else None),
        management=management,
        linked=True,
        lifecycle=fields.get("lifecycle"),
        catalog_state=fields.get("catalogstate"),
        distribution_verified=(fields.get("distribution") or {}).get("verified"),
        default_model=default or None,
        variants=fields.get("variants") or {},
        source="ez_code_static",
        model=default if default and default in models else "default",
        native_config=native or (previous.native_config if previous else None),
        profile_dir=profile,
        env_paths=paths,
        allow_env=fields.get("allowenv") or (previous.allow_env if previous else []),
        binary_exists=exists,
        binary_glibc_max=libc,
        available_models=list(dict.fromkeys(models)),
    )
    if not target.available_models and not target.catalog_state:
        try:
            target.available_models = native_models(target)
        except (ValueError, OSError, TypeError, AttributeError):
            target.catalog_state = "error"
    if target.model == "default" and len(target.available_models) == 1:
        target.model = target.available_models[0]
    return target


def load_ez_code_providers_static(
    instance_root: Path | None = None, *, probe_models: bool = False
) -> tuple[list[TargetSpec], Path | None]:
    root = resolve_ez_code_instance_root(instance_root)
    if not root:
        return [], None
    try:
        items = json.loads((root / "providers.json").read_text("utf-8"))
    except (ValueError, OSError):
        return [], root
    targets = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            target = _provider_target(item)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if target:
            if probe_models and not target.available_models and target.binary_exists:
                target.available_models = probe_harness_models(target.harness, target.executable)
            targets.append(target)
    return targets, root


async def load_ez_code_daemon_live(
    daemon_url: str | None = None, timeout_sec: float = 2.5, *, instance_root: Path | None = None
) -> dict[str, Any]:
    return await EzCodeClient(instance_root, daemon_url, timeout_sec).state()


def load_yaml_targets(targets_yaml: Path) -> list[TargetSpec]:
    """Load standalone target definitions from ez-bench targets.yaml."""
    if not targets_yaml.is_file():
        return []
    try:
        raw = yaml.safe_load(targets_yaml.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    entries = raw.get("targets") or []
    if not isinstance(entries, list):
        return []

    out: list[TargetSpec] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        data = dict(entry)
        data.pop("adapter_snapshot", None)
        data.setdefault("source", "yaml")
        harness = HarnessKind(str(data.get("harness", "opencode")))
        if data.get("ez_code_provider_id"):
            for key in ("executable", "profile_dir", "native_config", "env_paths", "linked"):
                data.pop(key, None)
            out.append(TargetSpec.model_validate(data))
            continue
        exe = str(data.get("executable") or "").strip() or (shutil.which(harness.value) or "")
        data["executable"] = exe
        exists, glibc_max = inspect_binary_glibc_max(exe)
        data["binary_exists"] = exists
        data["binary_glibc_max"] = glibc_max
        out.append(TargetSpec.model_validate(data))
    return out


def save_yaml_targets(targets_yaml: Path, targets: list[TargetSpec]) -> None:
    """Persist user-defined standalone targets to targets.yaml (never stores secret values)."""
    targets_yaml.parent.mkdir(parents=True, exist_ok=True)
    serializable = []
    for t in targets:
        d = t.model_dump(
            mode="json",
            exclude={
                "adapter_snapshot",
                "binary_exists",
                "binary_glibc_max",
                "available_models",
                "variants",
                "catalog_state",
                "lifecycle",
                "distribution_verified",
                "management",
                "provider_version",
                "provider_protocol",
                "default_model",
                "config_digest",
                "binary_digest",
                "source_target_id",
                "proxy_ready",
                "linked",
            },
        )
        if t.ez_code_provider_id:
            for key in ("executable", "profile_dir", "native_config", "env_paths"):
                d.pop(key, None)
        if any(k not in PATH_KEYS for k in t.env_paths):
            raise ValueError("허용된 프로필 경로 변수만 지정할 수 있습니다.")
        if redact_obj(d) != d:
            raise ValueError("타깃에 비밀값을 저장할 수 없습니다.")
        serializable.append(d)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=targets_yaml.parent, delete=False) as out:
        yaml.safe_dump({"targets": serializable}, out, sort_keys=False, allow_unicode=True)
    Path(out.name).replace(targets_yaml)


def link_target(provider: TargetSpec, target_id: str, model: str, name: str = "") -> TargetSpec:
    if not provider.ez_code_provider_id or model not in provider.available_models:
        raise ValueError("Provider에서 사용할 수 있는 모델을 선택하세요.")
    return TargetSpec(
        id=target_id,
        name=name or f"{provider.name} · {model}",
        model=model,
        harness=provider.harness,
        ez_code_provider_id=provider.ez_code_provider_id,
        source="yaml",
    )


def discover_local_cli_defaults() -> list[TargetSpec]:
    """Detect locally installed opencode / pi / omp binaries as quick-start target templates."""
    defaults: list[TargetSpec] = []
    for harness, label in (
        (HarnessKind.OPENCODE, "OpenCode (local CLI)"),
        (HarnessKind.PI, "Pi (local CLI)"),
        (HarnessKind.OMP, "OMP (local CLI)"),
    ):
        exe = shutil.which(harness.value)
        if not exe:
            continue
        exists, glibc_max = inspect_binary_glibc_max(exe)
        defaults.append(
            TargetSpec(
                id=f"local:{harness.value}",
                name=label,
                harness=harness,
                model="default",
                executable=str(Path(exe).resolve()),
                source="cli",
                profile_mode=ProfileMode.STOCK,
                pin_single_model=True,
                binary_exists=exists,
                binary_glibc_max=glibc_max,
                notes="Auto-detected local ELF binary; set model in UI or targets.yaml",
            )
        )
    return defaults


async def discover_all_targets(
    paths: BenchPaths,
    *,
    ez_code_root: Path | None = None,
    daemon_url: str | None = None,
    probe_models: bool = False,
    target_ids: list[str] | None = None,
    independent: bool = False,
) -> dict[str, Any]:
    """Avoid all instance discovery when planning a standalone selection."""
    yaml_targets = await asyncio.to_thread(load_yaml_targets, paths.targets_yaml)
    if target_ids is not None:
        yaml_targets = [t for t in yaml_targets if t.id in target_ids]
        independent = not (
            any(t.ez_code_provider_id for t in yaml_targets)
            or any(tid.startswith("ezcode:") for tid in target_ids)
        )
    local = await asyncio.to_thread(discover_local_cli_defaults)
    if target_ids is not None:
        local = [t for t in local if t.id in target_ids]
    if independent or ez_code_disabled():
        static, detected_root = [], None
        daemon_info = dict(
            connected=False,
            providers=[],
            features=[],
            checked_at=utc_now_iso(),
            transport="disabled" if ez_code_disabled() else "standalone",
            error=None,
        )
    else:
        (static, detected_root), daemon_info = await asyncio.gather(
            asyncio.to_thread(load_ez_code_providers_static, ez_code_root, probe_models=probe_models),
            load_ez_code_daemon_live(daemon_url, instance_root=ez_code_root),
        )
    by_id = {t.id: t for t in local + static}
    for t in local:
        try:
            t.available_models = native_models(t)
            if probe_models:
                detected = await asyncio.to_thread(probe_harness_models, t.harness, t.executable)
                t.available_models = list(dict.fromkeys([*t.available_models, *detected]))
        except (TypeError, ValueError, OSError, AttributeError):
            t.catalog_state = "error"
    seen_live = set()
    for item in daemon_info.pop("providers"):
        tid = f"ezcode:{item['id']}"
        if tid in seen_live:
            by_id[tid].catalog_state = "ambiguous"
            by_id[tid].linked = False
            continue
        try:
            target = _provider_target(item, by_id.get(tid))
        except (TypeError, ValueError, OSError, AttributeError):
            continue
        if target:
            seen_live.add(tid)
            target.source = "ez_code_daemon"
            by_id[tid] = target
    providers = [t for t in by_id.values() if t.ez_code_provider_id]
    for t in yaml_targets:
        if t.ez_code_provider_id:
            provider = by_id.get(f"ezcode:{t.ez_code_provider_id}")
            if provider and provider.linked and provider.harness == t.harness:
                # Linked targets inherit current provider paths and catalog, but
                # retain the explicitly selected model and benchmark settings.
                for key in (
                    "executable",
                    "native_config",
                    "profile_dir",
                    "env_paths",
                    "management",
                    "catalog_state",
                    "lifecycle",
                    "distribution_verified",
                    "default_model",
                    "variants",
                    "available_models",
                    "provider_protocol",
                    "provider_version",
                    "binary_exists",
                    "binary_glibc_max",
                ):
                    setattr(t, key, getattr(provider, key))
                t.allow_env = list(dict.fromkeys([*provider.allow_env, *t.allow_env]))
                t.linked = True
            else:
                t.catalog_state = "unavailable"
                t.linked = False
                t.notes = "연결한 Provider를 찾을 수 없습니다."
        elif not t.available_models:
            try:
                t.available_models = native_models(t)
            except (ValueError, OSError, AttributeError, TypeError):
                t.catalog_state = "error"
        by_id[t.id] = t
    return {
        "targets": list(by_id.values()),
        "providers": providers,
        "ez_code_instance_root": str(detected_root) if detected_root else None,
        "ez_code_daemon": {**daemon_info, "provider_count": len(providers)},
        "targets_yaml": str(paths.targets_yaml),
    }
