"""Runtime configuration, isolated paths, and corporate network discovery."""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass, field
from pathlib import Path

PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)

CA_ENV_KEYS = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "CURL_CA_BUNDLE",
)

SYSTEM_CA_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)


@dataclass(slots=True)
class BenchPaths:
    """All runtime files live strictly outside the source repository."""

    data_dir: Path
    config_dir: Path
    db_path: Path
    traces_dir: Path
    trials_dir: Path
    cache_dir: Path
    reports_dir: Path
    targets_yaml: Path

    @classmethod
    def resolve(
        cls,
        data_dir: Path | str | None = None,
        config_dir: Path | str | None = None,
    ) -> BenchPaths:
        home = Path.home()
        raw_data = data_dir or os.environ.get("EZ_BENCH_DATA_DIR") or (home / ".local" / "share" / "ez-bench")
        raw_cfg = config_dir or os.environ.get("EZ_BENCH_CONFIG_DIR") or (home / ".config" / "ez-bench")
        d = Path(raw_data).expanduser().resolve()
        c = Path(raw_cfg).expanduser().resolve()
        return cls(
            data_dir=d,
            config_dir=c,
            db_path=d / "db" / "ez-bench.sqlite3",
            traces_dir=d / "traces",
            trials_dir=d / "trials",
            cache_dir=d / "cache",
            reports_dir=d / "reports",
            targets_yaml=c / "targets.yaml",
        )

    def ensure_dirs(self) -> None:
        for p in (
            self.data_dir,
            self.db_path.parent,
            self.traces_dir,
            self.trials_dir,
            self.cache_dir,
            self.reports_dir,
            self.config_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
            try:
                p.chmod(0o700)
            except OSError:
                pass


@dataclass(slots=True)
class CorporateNetworkConfig:
    """Discovered host proxy and CA bundle metadata (never logs credentials)."""

    proxy_env: dict[str, str] = field(default_factory=dict)
    ca_bundle_path: str | None = None
    ca_env_keys_present: list[str] = field(default_factory=list)
    proxy_keys_present: list[str] = field(default_factory=list)

    @classmethod
    def discover(cls, env: dict[str, str] | None = None) -> CorporateNetworkConfig:
        source = os.environ if env is None else env
        proxy_env: dict[str, str] = {}
        proxy_keys: list[str] = []
        for k in PROXY_ENV_KEYS:
            val = source.get(k, "").strip()
            if val:
                proxy_env[k] = val
                proxy_keys.append(k)

        ca_keys: list[str] = []
        ca_path: str | None = None
        for k in CA_ENV_KEYS:
            val = source.get(k, "").strip()
            if val:
                ca_keys.append(k)
                if ca_path is None and Path(val).is_file():
                    ca_path = str(Path(val).resolve())

        if ca_path is None:
            for candidate in SYSTEM_CA_CANDIDATES:
                if Path(candidate).is_file():
                    ca_path = candidate
                    break

        return cls(
            proxy_env=proxy_env,
            ca_bundle_path=ca_path,
            ca_env_keys_present=ca_keys,
            proxy_keys_present=proxy_keys,
        )


def _real_os_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        return Path.home()


def ez_code_disabled() -> bool:
    return os.environ.get("EZ_BENCH_EZ_CODE", "auto").strip().lower() == "off"


def resolve_ez_code_instance_root(explicit: str | Path | None = None) -> Path | None:
    """Locate ez-code instance root read-only without mutating anything."""
    if ez_code_disabled():
        return None
    candidates: list[Path] = []
    if explicit:
        root = Path(explicit).expanduser()
        return root if (root / "providers.json").is_file() else None
    if env_root := os.environ.get("EZ_CODE_INSTANCE_ROOT"):
        root = Path(env_root).expanduser()
        return root if (root / "providers.json").is_file() else None
    for base in dict.fromkeys((Path.home(), _real_os_home())):
        candidates.extend(
            [
                base / ".local" / "share" / "ez-code",
                base / ".local" / "share" / "ez-code-dev",
            ]
        )
    for c in candidates:
        if (c / "providers.json").is_file():
            return c.resolve()
    return None


def resolve_ez_code_daemon_url(explicit: str | None = None) -> str | None:
    if ez_code_disabled():
        return None
    raw = explicit or os.environ.get("EZ_CODE_DAEMON_URL") or os.environ.get("EZ_CODE_URL")
    if not raw:
        return None
    return raw.strip().rstrip("/")
