"""Check packaged assets byte for byte, and run the installed wheel outside the checkout."""

import json
import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SMOKE = """
from importlib.metadata import version
from pathlib import Path
from fastapi.testclient import TestClient
from ez_bench import __version__
from ez_bench.server import create_app, _resolve_web_dist_dir

base=_resolve_web_dist_dir()
assert version("ez-bench") == __version__
assert base and base.name == "_web" and Path.cwd() in base.parents
with TestClient(create_app()) as client:
    assert client.get("/api/health").json()["version"] == __version__
    assert client.get("/").content == (base / "index.html").read_bytes()
    assert client.get("/api/runs").json()["total"] == 0
    assert client.get("/api/ez-code/status").json()["transport"] == "disabled"
    assert client.get("/api/v1/results/latest").json() == {"api_version": 1, "results": []}
    for file in base.rglob("*"):
        if file.is_file():
            response=client.get("/"+file.relative_to(base).as_posix())
            assert response.is_success and response.content == file.read_bytes()
print("Installed wheel serves the dashboard and all packaged assets")
"""


def main():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    dist = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dist").resolve()
    prefix = f"ez_bench-{version}"
    wheel = dist / (prefix + "-py3-none-any.whl")
    sdist = dist / (prefix + ".tar.gz")
    assets = ROOT / "web" / "dist"
    assert (assets / "index.html").is_file() and any(assets.glob("assets/*.js"))
    with zipfile.ZipFile(wheel) as z, tarfile.open(sdist) as tar:
        for f in assets.rglob("*"):
            if f.is_file():
                rel = f.relative_to(assets).as_posix()
                assert z.read("ez_bench/_web/" + rel) == f.read_bytes()
                assert tar.extractfile(prefix + "/web/dist/" + rel).read() == f.read_bytes()
        assert not any(
            s.endswith((".sqlite3", ".jsonl", ".log", "targets.yaml"))
            for s in [*z.namelist(), *tar.getnames()]
        )
    with tempfile.TemporaryDirectory(prefix="ez-bench-install-") as tmp:
        temp = Path(tmp)
        env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(temp / ".venv")}
        subprocess.run(
            ["uv", "sync", "--frozen", "--no-dev", "--no-install-project"], env=env, cwd=ROOT, check=True
        )
        python = str(temp / ".venv/bin/python")
        subprocess.run(
            ["uv", "pip", "install", "--python", python, "--no-deps", str(wheel)],
            env=env,
            cwd=temp,
            check=True,
        )
        env = {k: v for k, v in env.items() if not k.startswith(("EZ_CODE_", "EZ_BENCH_", "PYTHON"))}
        env.update(
            HOME=tmp,
            EZ_BENCH_EZ_CODE="off",
            EZ_CODE_INSTANCE_ROOT=str(temp / "absent"),
            EZ_BENCH_DATA_DIR=str(temp / "db"),
            EZ_BENCH_CONFIG_DIR=str(temp / "config"),
        )
        subprocess.run([python, "-I", "-c", SMOKE], cwd=temp, env=env, check=True)
        result = subprocess.check_output(
            [str(temp / ".venv/bin/ez-bench"), "results", "latest"], cwd=temp, env=env
        )
        assert json.loads(result) == {"api_version": 1, "results": []}


if __name__ == "__main__":
    main()
