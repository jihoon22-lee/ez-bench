"""Hybrid target discovery: ez-code providers.json (static) + live Daemon API + targets.yaml."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx
import yaml

from ez_bench.config import (
    BenchPaths,
    resolve_ez_code_daemon_url,
    resolve_ez_code_instance_root,
)
from ez_bench.models import HarnessKind, ProfileMode, TargetSpec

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
    for k, v in env_paths.items():
        if v:
            env[k] = _expand_user_var(v)
    for key in allow_env:
        if key in os.environ:
            env[key] = os.environ[key]
    for net_key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS"):
        if net_key in os.environ:
            env[net_key] = os.environ[net_key]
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
            cand = token
        elif len(parts) >= 2 and not parts[0].startswith("-"):
            cand = f"{parts[0]}/{parts[1]}"
        else:
            continue
        if cand not in seen:
            seen.add(cand)
            models.append(cand)
    return models[:200]


def load_ez_code_providers_static(
    instance_root: Path | None = None,
    *,
    probe_models: bool = False,
) -> tuple[list[TargetSpec], Path | None]:
    """Read ez-code's providers.json read-only and turn registered providers into TargetSpecs."""
    root = resolve_ez_code_instance_root(instance_root)
    if root is None:
        return [], None
    providers_file = root / "providers.json"
    try:
        raw = json.loads(providers_file.read_text(encoding="utf-8"))
    except Exception:
        return [], root
    if not isinstance(raw, list):
        return [], root

    targets: list[TargetSpec] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("ID") or item.get("id") or "").strip()
        if not pid:
            continue
        name = str(item.get("Name") or item.get("name") or pid).strip()
        protocol = str(item.get("Protocol") or item.get("protocol") or "").strip()
        executable = str(item.get("Executable") or item.get("executable") or "").strip()
        profile = str(item.get("Profile") or item.get("profile") or "").strip() or None
        native_cfg = str(item.get("nativeConfig") or item.get("NativeConfig") or "").strip() or None
        raw_env = item.get("env") or item.get("Env") or {}
        env_paths = {str(k): _expand_user_var(str(v)) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}
        allow_env = [str(x) for x in (item.get("allowEnv") or item.get("AllowEnv") or [])]

        harness = _protocol_to_harness(protocol, executable)
        if not executable:
            executable = shutil.which(harness.value) or ""
        exists, glibc_max = inspect_binary_glibc_max(executable)

        avail_models: list[str] = []
        if probe_models and exists:
            avail_models = probe_harness_models(harness, executable, env_paths=env_paths, allow_env=allow_env)
        default_model = avail_models[0] if avail_models else "default"

        targets.append(
            TargetSpec(
                id=f"ezcode:{pid}",
                name=f"{name} ({harness.value})",
                harness=harness,
                model=default_model,
                executable=executable,
                source="ez_code_static",
                ez_code_provider_id=pid,
                profile_dir=profile,
                native_config=native_cfg,
                env_paths=env_paths,
                allow_env=allow_env,
                available_models=avail_models,
                binary_exists=exists,
                binary_glibc_max=glibc_max,
                notes=f"Imported read-only from {providers_file}",
            )
        )
    return targets, root


async def load_ez_code_daemon_live(daemon_url: str | None = None, timeout_sec: float = 2.5) -> dict[str, Any]:
    """Query a live ez-code Daemon read-only for real-time provider state & models."""
    url = resolve_ez_code_daemon_url(daemon_url)
    if not url:
        return {"connected": False, "url": None, "providers": [], "error": "EZ_CODE_DAEMON_URL not configured"}
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, trust_env=False) as client:
            health = await client.get(f"{url}/ipc/health")
            state_resp = await client.get(f"{url}/api/state")
            if state_resp.status_code != 200:
                return {
                    "connected": health.status_code == 200,
                    "url": url,
                    "providers": [],
                    "error": f"/api/state returned HTTP {state_resp.status_code}",
                }
            state = state_resp.json()
            providers = state.get("providers") or []
            return {
                "connected": True,
                "url": url,
                "providers": providers if isinstance(providers, list) else [],
                "error": None,
            }
    except Exception as exc:
        return {"connected": False, "url": url, "providers": [], "error": str(exc)}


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
        data.setdefault("source", "yaml")
        harness = HarnessKind(str(data.get("harness", "opencode")))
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
        d = t.model_dump(mode="json", exclude={"binary_exists", "binary_glibc_max"})
        serializable.append(d)
    targets_yaml.write_text(
        yaml.safe_dump({"targets": serializable}, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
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
                model="pics/PICS LLM",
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
) -> dict[str, Any]:
    """Hybrid discovery: ez-code static + live Daemon + targets.yaml + local CLI fallbacks."""
    by_id: dict[str, TargetSpec] = {}

    for t in discover_local_cli_defaults():
        by_id[t.id] = t

    ez_targets, detected_root = load_ez_code_providers_static(ez_code_root, probe_models=probe_models)
    for t in ez_targets:
        by_id[t.id] = t

    daemon_info = await load_ez_code_daemon_live(daemon_url)
    if daemon_info["connected"]:
        for prov in daemon_info["providers"]:
            if not isinstance(prov, dict):
                continue
            pid = str(prov.get("id") or "").strip()
            if not pid:
                continue
            tid = f"ezcode:{pid}"
            models_raw = prov.get("models") or []
            live_models: list[str] = []
            for m in models_raw:
                if isinstance(m, str):
                    live_models.append(m)
                elif isinstance(m, dict):
                    mp = str(m.get("providerID") or m.get("provider") or "").strip()
                    mid = str(m.get("id") or "").strip()
                    if mp and mid:
                        live_models.append(f"{mp}/{mid}")
                    elif mid:
                        live_models.append(mid)
            if tid in by_id:
                existing = by_id[tid]
                if live_models:
                    existing.available_models = live_models
                    if existing.model == "default":
                        existing.model = live_models[0]
                existing.source = "ez_code_daemon"
            else:
                harness = _protocol_to_harness(str(prov.get("protocol") or ""), str(prov.get("executable") or ""))
                exe = str(prov.get("executable") or "") or (shutil.which(harness.value) or "")
                exists, glibc_max = inspect_binary_glibc_max(exe)
                by_id[tid] = TargetSpec(
                    id=tid,
                    name=f"{prov.get('name') or pid} ({harness.value} · live)",
                    harness=harness,
                    model=live_models[0] if live_models else "default",
                    executable=exe,
                    source="ez_code_daemon",
                    ez_code_provider_id=pid,
                    available_models=live_models,
                    binary_exists=exists,
                    binary_glibc_max=glibc_max,
                )

    # Standalone targets.yaml has highest precedence (explicit overrides & custom Model x Harness combos)
    for t in load_yaml_targets(paths.targets_yaml):
        by_id[t.id] = t

    return {
        "targets": list(by_id.values()),
        "ez_code_instance_root": str(detected_root) if detected_root else None,
        "ez_code_daemon": {
            "connected": daemon_info["connected"],
            "url": daemon_info["url"],
            "provider_count": len(daemon_info["providers"]),
            "error": daemon_info["error"],
        },
        "targets_yaml": str(paths.targets_yaml),
    }
