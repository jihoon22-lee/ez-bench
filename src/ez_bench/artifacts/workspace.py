"""Bounded snapshots. Neither git nor Python is required in the task image."""

from __future__ import annotations

import asyncio
import base64
import binascii
import difflib
import shlex
from pathlib import Path

# Store the bounded snapshots with temporary Harbor evidence until log sync.
# Bash is already required to launch the CLI. Emit tabular, base64-encoded paths
# and contents so hostile filenames cannot be interpreted by the host shell.
SNAPSHOT = r"""
set -euo pipefail
export LC_ALL=C
case "$PWD" in /|/proc|/sys|/dev|/tmp|/logs|/tests|/root) exit 2;; esac
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo git
else
    echo workspace
fi
budget=2097152
count=0
find . \( -type d \( -name .git -o -name .venv -o -name .cache -o -name node_modules -o -name __pycache__ \) -prune \) -o \
  \( -type f ! -name '.env*' ! -name '*.pem' ! -name '*.key' ! -name 'auth.json' ! -name '*.sqlite*' ! -name '*.db' \
     ! -name '*credentials*' ! -name 'id_rsa*' ! -name 'id_ed25519*' -printf '%s\t%T@\t%p\0' \) |
while IFS=$'\t' read -r -d '' size modified file; do
    count=$((count + 1))
    if (( count > 1500 )); then echo 'limit'; break; fi
    [[ -f "$file" && ! -L "$file" ]] || continue
    name=$(printf %s "$file" | base64 -w0)
    if (( size <= 131072 && budget >= size )); then
        budget=$((budget - size))
        printf '%s\t%s\t%s\t' "$name" "$size" "$modified"
        head -c 131072 -- "$file" | base64 -w0
        printf '\n'
    else
        printf '%s\t%s\t%s\t-\n' "$name" "$size" "$modified"
    fi
done
echo complete
"""


async def snapshot(environment, label: str) -> bool:
    try:
        async with asyncio.timeout(6):
            command = f"bash -c {shlex.quote(SNAPSHOT)} > /logs/agent/ez-{label}.snapshot"
            res = await environment.exec(command=command, user="root", timeout_sec=5)
            return res.return_code == 0
    except Exception:
        return False


def _read(path: Path) -> tuple[str, dict[str, tuple[int, str, bytes | None]], bool]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 5_000_000:
        return "", {}, True
    items = {}
    partial = False
    complete = False
    with path.open("rb") as f:
        kind = f.readline().strip().decode("ascii", "replace")
        if kind not in ("git", "workspace"):
            return "", {}, True
        for row in f:
            if row == b"complete\n":
                complete = True
                break
            try:
                name, size, stamp, payload = row.rstrip(b"\n").split(b"\t")
                key = base64.b64decode(name, validate=True).decode("utf-8", "replace").removeprefix("./")
                content = None if payload == b"-" else base64.b64decode(payload, validate=True)
                items[key] = (int(size), stamp.decode("ascii"), content)
            except (ValueError, binascii.Error):
                partial = True
    return kind, items, partial or not complete


def workspace_diff(agent: Path) -> tuple[str, str]:
    before_type, before, cut_a = _read(agent / "ez-before.snapshot")
    after_type, after, cut_b = _read(agent / "ez-after.snapshot")
    if not before_type or not after_type:
        return "", "unavailable"
    out = []
    limited = cut_a or cut_b
    for name in sorted(before.keys() | after.keys()):
        old = before.get(name, (0, "", b""))
        new = after.get(name, (0, "", b""))
        if old == new or (name in before and name in after and old[2] is not None and old[2] == new[2]):
            continue
        if (cut_b and name not in after) or (cut_a and name not in before):
            continue
        out.append(f"diff --git a/{name} b/{name}\n")
        if name not in before:
            out.append("new file\n")
        elif name not in after:
            out.append("deleted file\n")
        if old[2] is None or new[2] is None or b"\0" in old[2] or b"\0" in new[2]:
            out.append(f"Binary or large file ({old[0]} → {new[0]} bytes)\n")
        else:
            a = old[2].decode("utf-8", "replace").splitlines()
            b = new[2].decode("utf-8", "replace").splitlines()
            if len(a) + len(b) > 6000:
                out.append(f"Large text file ({old[0]} → {new[0]} bytes)\n")
                limited = True
            else:
                out.extend(
                    x + "\n"
                    for x in difflib.unified_diff(
                        a,
                        b,
                        f"a/{name}" if name in before else "/dev/null",
                        f"b/{name}" if name in after else "/dev/null",
                        lineterm="",
                    )
                )
        if sum(map(len, out)) > 64000:
            limited = True
            break
    text = "".join(out)[:64000]
    if limited:
        return text + "\n… snapshot limited …\n", "partial"
    return text, before_type if text else "unchanged"
