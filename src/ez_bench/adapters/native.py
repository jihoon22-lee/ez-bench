"""Read-only native config resolution and ephemeral, single-provider staging."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import json5
import yaml

from ez_bench.models import HarnessKind, ProfileMode, TargetSpec
from ez_bench.redaction import redact_obj

OC = HarnessKind.OPENCODE
PI = HarnessKind.PI
OMP = HarnessKind.OMP


def native_path(target: TargetSpec) -> Path | None:
    if target.native_config:
        path = Path(target.native_config).expanduser()
        if not path.is_absolute() and target.profile_dir:
            path = Path(target.profile_dir).expanduser() / "config" / path
        return path
    profile = Path(target.profile_dir).expanduser() if target.profile_dir else None
    if target.harness == OC:
        default = profile / "config" if profile else Path.home() / ".config"
        directory = Path(target.env_paths.get("XDG_CONFIG_HOME", default)) / "opencode"
        return next(
            (p for p in (directory / "opencode.json", directory / "opencode.jsonc") if p.is_file()), None
        )
    if target.harness in (PI, OMP):
        directory = profile or Path.home() / (".pi" if target.harness == PI else ".omp") / "agent"
        names = ("models.json",) if target.harness == PI else ("models.yml", "models.yaml", "models.json")
        return next((directory / n for n in names if (directory / n).is_file()), None)
    return None


def read_config(path: Path) -> dict:
    if not path.is_file() or path.is_symlink():
        raise ValueError("Native configuration must be a regular file")
    try:
        raw = path.read_text("utf-8")
        if path.suffix in (".yml", ".yaml"):
            data = yaml.safe_load(raw)
        else:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = json5.loads(raw)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError("Native 설정을 읽을 수 없습니다. JSON·JSONC·YAML 형식을 확인하세요.") from exc
    if not isinstance(data, dict):
        raise ValueError("Invalid native configuration")
    return data


def native_models(target: TargetSpec) -> list[str]:
    path = native_path(target)
    if not path:
        return []
    config = read_config(path)
    found = []
    for name, item in (config.get("providers") or config.get("provider") or {}).items():
        if not isinstance(item, dict):
            continue
        for model in item.get("models") or []:
            mid = model.get("id") if isinstance(model, dict) else model
            if isinstance(mid, str):
                found.append(f"{name}/{mid}")
    return list(dict.fromkeys(found))


@lru_cache(maxsize=128)
def _digest(path: str, size: int, mtime: int, inode: int) -> str:
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def binary_digest(target: TargetSpec) -> str | None:
    path = Path(target.executable).resolve()
    if not path.is_file():
        return None
    st = path.stat()
    return _digest(str(path), st.st_size, st.st_mtime_ns, st.st_ino)


def profile_files(target: TargetSpec, mode: ProfileMode) -> list[tuple[Path, str]]:
    """Keep project/session databases and unrelated credentials out of snapshots."""
    if mode != ProfileMode.USER or target.harness not in (OC, PI, OMP):
        return []
    base = Path(target.profile_dir).expanduser() if target.profile_dir else None
    if target.harness == OC:
        default = base / "config" if base else Path.home() / ".config"
        root = Path(target.env_paths.get("XDG_CONFIG_HOME", default)) / "opencode"
        names = ("AGENTS.md", "agents", "commands", "plugins", "skills", "tools", "themes")
        dest = "config/opencode"
    else:
        root = base or Path.home() / (".pi" if target.harness == PI else ".omp") / "agent"
        names = (
            "AGENTS.md",
            "settings.json",
            "config.yml",
            "skills",
            "prompts",
            "extensions",
            "themes",
            "agents",
        )
        dest = "agent"
    pairs = []
    for name in names:
        source = root / name
        if source.is_symlink():
            continue
        for p in [source] if source.is_file() else source.rglob("*"):
            if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
                continue
            if p.suffix in (".db", ".sqlite", ".sqlite3", ".jsonl", ".pem", ".key") or p.name in (
                "auth.json",
                ".env",
            ):
                continue
            pairs.append((p, f"{dest}/{p.relative_to(root)}"))
    return sorted(pairs)


@dataclass
class NativeProfile:
    path: Path | None
    config: dict = field(repr=False)
    settings: dict = field(repr=False)
    url_key: str
    upstream: str | None = field(repr=False)
    provider: str
    auth_header: str
    api_key: str | None = field(repr=False)
    files: list[tuple[Path, str]] = field(repr=False)
    digest: str
    auth: tuple[str, dict] | None = field(default=None, repr=False)

    def render(self, proxy_url: str | None) -> str:
        if proxy_url:
            self.settings[self.url_key] = proxy_url
            if self.api_key:
                self.settings["apiKey"] = "ez-bench-proxy"
        if self.path and self.path.suffix in (".yaml", ".yml"):
            return yaml.safe_dump(self.config, sort_keys=False, allow_unicode=True)
        return json.dumps(self.config, ensure_ascii=False)


def _resolve_key(raw: Any, env: dict[str, str]) -> str | None:
    if not isinstance(raw, str) or not raw or raw.startswith(("!", "{file:")):
        return None
    if raw in env:
        return env[raw]
    match = re.fullmatch(r"(?:\{env:|\$\{?)([A-Za-z_][A-Za-z0-9_]*)\}?", raw)
    if match:
        return env.get(match[1])
    if re.fullmatch(r"[A-Z][A-Z0-9_]*(?:KEY|TOKEN)", raw):
        return None
    return raw


def prepare_native(target: TargetSpec, mode: ProfileMode, env: dict[str, str] | None = None) -> NativeProfile:
    path = native_path(target)
    cfg = read_config(path) if path else {}
    provider, _, model_id = target.model.partition("/")
    group = "provider" if "provider" in cfg and "providers" not in cfg else "providers"
    providers = cfg.get(group) or {}
    if not isinstance(providers, dict):
        raise ValueError("Native Provider 형식을 확인하세요.")
    selected = providers.get(provider, {})
    if not isinstance(selected, dict):
        raise ValueError("Invalid Provider")
    if mode == ProfileMode.STOCK:
        cfg = {group: {provider: selected}} if selected else {}
    if target.harness == OC:
        key = "settings" if group == "providers" else "options"
        settings = selected.setdefault(key, {})
        url_key = "baseURL"
    else:
        settings = selected
        url_key = "baseUrl"
    if not isinstance(settings, dict):
        raise ValueError("Invalid Provider settings")
    url_key = next((k for k in (url_key, "baseURL", "baseUrl", "base_url") if k in settings), url_key)
    original = settings.get(url_key)
    upstream = target.base_url or original
    if upstream:
        u = urlsplit(upstream)
        if (
            u.scheme not in ("https", "http")
            or not u.hostname
            or u.username
            or u.password
            or u.query
            or u.fragment
        ):
            upstream = None
    if not selected.get("models") and target.base_url and model_id:
        if target.harness == OC:
            selected.update(package="@ai-sdk/openai-compatible", models={model_id: {"name": model_id}})
        elif target.harness in (PI, OMP):
            selected.update(api="openai-completions", models=[{"id": model_id, "name": model_id}])
        cfg.setdefault(group, {})[provider] = selected
    allowed = env or {}
    api_key = allowed.get(target.api_key_env or "")
    if not api_key and original == upstream:
        api_key = _resolve_key(settings.get("apiKey"), allowed)
    if target.base_url:
        if original and original.rstrip("/") != target.base_url.rstrip("/"):
            # A custom endpoint never inherits credentials for a different upstream.
            settings.pop("apiKey", None)
            settings.pop("headers", None)
            selected.pop("headers", None)
        settings[url_key] = target.base_url
        if api_key or target.api_key_env:
            # Keep the shape of the redacted fingerprint stable between planning
            # and runtime. Planning does not load any credential environment values.
            settings["apiKey"] = api_key or "[REDACTED]"
    header = (
        "x-api-key"
        if "anthropic" in str(selected.get("api") or selected.get("package") or "")
        else "Authorization"
    )
    files = profile_files(target, mode)
    safe_cfg = redact_obj(cfg)
    fingerprint = hashlib.sha256(json.dumps(safe_cfg, sort_keys=True, default=str).encode())
    for source, dest in files:
        fingerprint.update(dest.encode())
        if source.suffix in (".yml", ".yaml", ".json", ".jsonc"):
            try:
                fingerprint.update(
                    json.dumps(redact_obj(read_config(source)), sort_keys=True, default=str).encode()
                )
            except ValueError:
                continue
        else:
            fingerprint.update(str(source.stat().st_mtime_ns).encode())
    native = NativeProfile(
        path, cfg, settings, url_key, upstream, provider, header, api_key, files, fingerprint.hexdigest()
    )
    if env is not None:
        native.auth = auth_entry(target, native)
    return native


def auth_entry(target: TargetSpec, native: NativeProfile) -> tuple[str, dict] | None:
    """Copy just the selected auth entry when native credentials are needed."""
    if native.api_key:
        return None
    base = Path(target.profile_dir).expanduser() if target.profile_dir else None
    if target.harness == OC:
        default = base / "data" if base else Path.home() / ".local" / "share"
        path = Path(target.env_paths.get("XDG_DATA_HOME", default)) / "opencode" / "auth.json"
        dest = "data/opencode/auth.json"
    elif target.harness in (PI, OMP):
        home = base or Path.home() / (".pi" if target.harness == PI else ".omp") / "agent"
        path = home / "auth.json"
        dest = "agent/auth.json"
    else:
        return None
    if target.base_url or not path.is_file():
        return None
    entry = read_config(path).get(native.provider)
    return (dest, {native.provider: entry}) if entry else None
