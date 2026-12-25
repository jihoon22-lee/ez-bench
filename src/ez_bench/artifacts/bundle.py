"""Portable datasets and optional prebuilt Docker images for isolated evaluation."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from ez_bench.catalog import (
    benchmark_cache_dir,
    discover_cached_tasks,
    get_benchmark,
    invalidate_catalog_cache,
)
from ez_bench.config import BenchPaths
from ez_bench.execution.policy import offline_constraints, task_digest
from ez_bench.models import utc_now_iso
from ez_bench.redaction import redact_text


def checksum(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _docker(*args: str, timeout: int = 1200) -> str:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)
    if proc.returncode:
        raise ValueError(redact_text(f"Docker {args[0]} failed: {proc.stderr[-400:]}"))
    return proc.stdout.strip()


def image_ref(task: Path) -> str:
    return "ez-bench-cache/task:" + task_digest(task).split(":")[1][:24]


def image_id(ref: str) -> str | None:
    try:
        return _docker("image", "inspect", "--format={{.Id}}", ref, timeout=15)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def prepare_image(task: Path) -> str:
    ref = image_ref(task)
    if image_id(ref):
        return ref
    cfg = tomllib.loads((task / "task.toml").read_text("utf-8"))
    original = (cfg.get("environment") or {}).get("docker_image")
    if original:
        if not image_id(original):
            _docker("pull", original)
        _docker("tag", original, ref)
    elif (task / "environment/Dockerfile").is_file():
        _docker("build", "-q", "-t", ref, str(task / "environment"))
    else:
        raise ValueError(f"{task.name}: 단일 Docker 이미지를 준비할 수 없습니다.")
    return ref


def check_task(task: Path, *, verify_runtime: bool = False) -> dict:
    ref = image_ref(task)
    reasons = offline_constraints(task)
    ident = image_id(ref)
    if not ident:
        reasons.append("폐쇄망용 이미지가 없습니다. 온라인 환경에서 이미지 포함 번들을 만드세요.")
    elif verify_runtime and not reasons:
        commands = ["bash", "python3", "find", "base64"]
        if task.name.startswith("polyglot_cpp_"):
            commands.extend(["cmake", "make", "g++"])
        try:
            _docker(
                "run",
                "--rm",
                "--network=none",
                "--pull=never",
                "--entrypoint",
                "sh",
                ref,
                "-c",
                " && ".join(f"command -v {c}" for c in commands),
                timeout=30,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            reasons.append(f"격리 실행 또는 런타임 확인 실패 ({', '.join(commands)})")
    return {
        "task_id": task.name,
        "image": ref,
        "image_digest": ident,
        "ready": not reasons,
        "reasons": reasons,
    }


def preflight(
    paths: BenchPaths,
    benchmarks: list[str],
    task_ids: list[str] | None = None,
    *,
    verify_runtime: bool = True,
) -> dict:
    rows = []
    requested = set(task_ids or [])
    for bid in benchmarks:
        if not get_benchmark(bid):
            raise ValueError(f"Unknown benchmark: {bid}")
        tasks = discover_cached_tasks(paths, bid)
        if not tasks:
            rows.append(
                {"benchmark_id": bid, "task_id": None, "ready": False, "reasons": ["데이터셋 미캐시"]}
            )
        rows.extend(
            {"benchmark_id": bid, **check_task(task, verify_runtime=verify_runtime)}
            for task in tasks
            if not requested or task.name in requested
        )
    rows.extend(
        {"benchmark_id": None, "task_id": missing, "ready": False, "reasons": ["태스크 미캐시"]}
        for missing in sorted(requested - {row["task_id"] for row in rows})
    )
    return {
        "ready": bool(rows) and all(r["ready"] for r in rows),
        "tasks": rows,
        "ready_count": sum(bool(r["ready"]) for r in rows),
        "total": len(rows),
    }


def export_offline_bundle(
    output_tar_gz: Path,
    paths: BenchPaths,
    *,
    benchmarks: list[str],
    include_docker_images: list[str] | None = None,
    prepare_images: bool = False,
    task_ids: list[str] | None = None,
) -> dict[str, Any]:
    if not benchmarks or any(not get_benchmark(bid) for bid in benchmarks):
        raise ValueError("Select known benchmarks")
    if output_tar_gz.resolve().is_relative_to(Path(__file__).resolve().parents[3]):
        raise ValueError("저장소 밖의 경로를 지정하세요.")
    output_tar_gz.parent.mkdir(parents=True, exist_ok=True)
    images = set(include_docker_images or [])
    selected = set(task_ids or [])
    found = set()
    manifest = {
        "version": 2,
        "benchmarks": {},
        "versions": {},
        "files": {},
        "tasks": {},
        "created_at": utc_now_iso(),
        "docker_images": [],
        "image_digests": {},
    }
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=paths.cache_dir) as tmp,
        tempfile.TemporaryDirectory(dir=output_tar_gz.parent) as stage,
    ):
        output = Path(stage) / "bundle.tar.gz"
        with tarfile.open(output, "w:gz", compresslevel=1) as tar:

            def add_file(path: Path, name: str) -> None:
                manifest["files"][name] = checksum(path)
                info = tar.gettarinfo(str(path), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as stream:
                    tar.addfile(info, stream)

            for bid in dict.fromkeys(benchmarks):
                tasks = [t for t in discover_cached_tasks(paths, bid) if not selected or t.name in selected]
                if not tasks:
                    raise ValueError(f"{bid}: 내보낼 캐시 태스크가 없습니다.")
                manifest["benchmarks"][bid] = [t.name for t in tasks]
                manifest["versions"][bid] = get_benchmark(bid).harbor_dataset
                for task in tasks:
                    found.add(task.name)
                    if prepare_images:
                        reasons = offline_constraints(task)
                        if reasons:
                            raise ValueError(f"{task.name}: {reasons[0]}")
                        images.add(prepare_image(task))
                    rel = task.relative_to(benchmark_cache_dir(paths, bid))
                    root = f"datasets/{bid}/{rel.as_posix()}"
                    manifest["tasks"][root] = task_digest(task)
                    for path in sorted(task.rglob("*")):
                        if path.is_symlink():
                            raise ValueError("Bundle requires regular files")
                        if path.is_file():
                            add_file(path, f"{root}/{path.relative_to(task).as_posix()}")
            if selected - found:
                raise ValueError("요청한 태스크가 캐시에 없습니다.")
            if images:
                for name in sorted(images):
                    if name.startswith("-") or not image_id(name):
                        raise ValueError("이미지를 확인할 수 없습니다.")
                    manifest["image_digests"][name] = image_id(name)
                manifest["docker_images"] = sorted(images)
                archive = Path(tmp) / "images.tar"
                _docker("save", "-o", str(archive), *sorted(images))
                add_file(archive, "images/docker-images.tar")
            raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()
            header = tarfile.TarInfo("manifest.json")
            header.size = len(raw)
            tar.addfile(header, io.BytesIO(raw))
        digest = checksum(output)
        os.replace(output, output_tar_gz)
    return {
        "bundle_path": str(output_tar_gz),
        "sha256": digest,
        "size_bytes": output_tar_gz.stat().st_size,
        "manifest": manifest,
    }


def _extract_verified_archive(bundle_tar_gz: Path, stage: Path) -> dict[str, Any]:
    with tarfile.open(bundle_tar_gz, "r:gz") as archive:
        names: set[str] = set()
        for m in archive:
            path = Path(m.name)
            if (
                not m.isfile()
                or m.name in names
                or path.is_absolute()
                or ".." in path.parts
                or path.as_posix() != m.name
                or (
                    m.name not in ("manifest.json", "images/docker-images.tar")
                    and not m.name.startswith("datasets/")
                )
            ):
                raise ValueError("Invalid bundle file")
            names.add(m.name)
            archive.extract(m, stage, filter="data")
    if "manifest.json" not in names:
        raise ValueError("Bundle manifest missing")
    manifest = json.loads((stage / "manifest.json").read_text("utf-8"))
    if manifest.get("version") != 2:
        raise ValueError("검증 가능한 v2 번들을 다시 내보내세요.")
    if set(manifest["files"]) != names - {"manifest.json"}:
        raise ValueError("Bundle manifest file set mismatch")
    for filename, digest in manifest["files"].items():
        if checksum(stage / filename) != digest:
            raise ValueError("Bundle file checksum mismatch")
    for bid, dataset in manifest["versions"].items():
        spec = get_benchmark(bid)
        if not spec or spec.harbor_dataset != dataset:
            raise ValueError("Dataset version mismatch")
    return manifest


def _validate_bundle_tasks(stage: Path, paths: BenchPaths, manifest: dict[str, Any]) -> list[tuple[Path, Path]]:
    replacements: list[tuple[Path, Path]] = []
    for root, digest in manifest["tasks"].items():
        path = Path(root)
        if (
            path.is_absolute()
            or ".." in path.parts
            or len(path.parts) not in (3, 4)
            or path.parts[0] != "datasets"
            or path.parts[1] not in manifest["versions"]
            or path.name not in manifest["benchmarks"][path.parts[1]]
        ):
            raise ValueError("Invalid task root")
        if task_digest(stage / path) != digest:
            raise ValueError("Task integrity mismatch")
        dest = paths.cache_dir / path
        if not dest.resolve().is_relative_to(paths.cache_dir):
            raise ValueError("Invalid destination")
        if dest.exists():
            if task_digest(dest) != digest:
                raise ValueError(f"기존 태스크와 내용이 다릅니다. {path.name}")
            continue
        replacements.append((stage / path, dest))
    return replacements


def _load_bundle_images(stage: Path, manifest: dict[str, Any]) -> bool:
    images = stage / "images/docker-images.tar"
    if not images.is_file():
        return False
    expected = manifest.get("image_digests") or {}
    if not expected or set(expected) != set(manifest["docker_images"]):
        raise ValueError("Invalid image manifest")
    for name, ident in expected.items():
        current = image_id(name)
        if current and current != ident:
            raise ValueError("기존 이미지 태그와 내용이 다릅니다.")
    _docker("load", "-i", str(images))
    if any(image_id(k) != v for k, v in expected.items()):
        raise ValueError("Image digest mismatch")
    return True


def import_offline_bundle(
    bundle_tar_gz: Path, paths: BenchPaths, expected_sha256: str | None = None
) -> dict[str, Any]:
    if not bundle_tar_gz.is_file():
        raise FileNotFoundError(str(bundle_tar_gz))
    if expected_sha256 and checksum(bundle_tar_gz) != expected_sha256.strip().lower():
        raise ValueError("Bundle SHA-256 mismatch")
    paths.ensure_dirs()
    with tempfile.TemporaryDirectory(dir=paths.cache_dir) as tmp:
        stage = Path(tmp)
        manifest = _extract_verified_archive(bundle_tar_gz, stage)
        replacements = _validate_bundle_tasks(stage, paths, manifest)
        loaded = _load_bundle_images(stage, manifest)
        for source, dest in replacements:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, dest)
    invalidate_catalog_cache()
    return {"imported_to": str(paths.cache_dir), "manifest": manifest, "loaded_images": loaded}
