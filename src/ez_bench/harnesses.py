"""Built-in adapter contracts for discovery, invocation, staging and event decoding."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ez_bench.models import HarnessKind, ProfileMode


@dataclass(frozen=True, slots=True)
class AdapterSpec:
    kind: HarnessKind
    title: str
    protocol: str = ""
    probe: tuple[str, ...] = ()
    family: Literal["opencode", "agent", "generic"] = "generic"
    configs: tuple[str, ...] = ()
    stock_flags: tuple[str, ...] = ()
    delegation_tool: str | None = None
    pin_roles: bool = False
    base_args: tuple[str, ...] = ()

    @property
    def verified(self) -> bool:
        return bool(self.probe and self.configs)

    @property
    def profile_dir(self) -> str:
        return "." + self.kind.value

    def destination(self, source: Path | None) -> str | None:
        if not self.configs:
            return None
        if self.family == "opencode":
            return "config/opencode/opencode.json"
        if source and source.suffix == ".json":
            return "agent/models.json"
        return "agent/" + self.configs[0]

    def build(
        self,
        model: str,
        level: str | None,
        root: str,
        profile: ProfileMode,
        pinned: bool,
        env: dict[str, str],
    ) -> tuple[list[str], list[str]]:
        notes = []
        if self.family == "opencode":
            env.setdefault("HOME", root + "/home")
            for key, directory in (
                ("CONFIG", "config"),
                ("DATA", "data"),
                ("CACHE", "cache"),
                ("STATE", "state"),
            ):
                env.setdefault(f"XDG_{key}_HOME", root + "/" + directory)
            if level and "#" not in model:
                model = f"{model}#{level}"
            notes.append(
                "opencode isolated stock XDG profile (no user plugins/skills)"
                if profile == ProfileMode.STOCK
                else "opencode user profile snapshot (copy-on-write inside sandbox)"
            )
            return [*self.base_args, "--model", model], notes
        if self.family == "agent":
            env["PI_CODING_AGENT_DIR"] = root + "/agent"
            args = ["--print", "--mode", "json", "--no-session"]
            if not self.pin_roles:
                args.extend(["--agent-dir", root + "/agent"])
            args.extend(["--model", model])
            if self.pin_roles:
                args.append("--no-pty")
                if pinned:
                    args.extend(
                        [
                            "--smol",
                            model,
                            "--slow",
                            model,
                            "--plan",
                            model,
                            "--no-prewalk",
                            "--no-judge",
                            "--no-spotlight",
                            "--offline",
                        ]
                    )
                    notes.append(
                        "omp single-model pinned (smol/slow/plan locked to target model, native tools kept)"
                    )
            if level:
                args.extend(["--thinking", level])
            if profile == ProfileMode.STOCK:
                args.extend(self.stock_flags)
                notes.append(f"{self.kind.value} stock mode (built-in tools preserved)")
            else:
                notes.append(f"{self.kind.value} user profile snapshot (extensions enabled)")
            return args, notes
        return ([*self.base_args, "--model", model] if self.base_args else []), [
            f"{self.title} headless CLI harness"
        ]


ADAPTERS = {
    spec.kind: spec
    for spec in (
        AdapterSpec(
            HarnessKind.OPENCODE,
            "OpenCode",
            "opencode-v2",
            ("models",),
            "opencode",
            ("opencode.json", "opencode.jsonc"),
            delegation_tool="subagent",
            base_args=("run", "--standalone", "--auto", "--format", "json", "--archived"),
        ),
        AdapterSpec(
            HarnessKind.PI,
            "Pi",
            "pi-rpc",
            ("--list-models",),
            "agent",
            ("models.json",),
            (
                "--no-extensions",
                "--no-mcp",
                "--no-skills",
                "--no-prompt-templates",
                "--no-context-files",
                "--no-themes",
            ),
        ),
        AdapterSpec(
            HarnessKind.OMP,
            "OMP",
            "omp-acp",
            ("--list-models",),
            "agent",
            ("models.yml", "models.yaml", "models.json"),
            ("--no-extensions",),
            delegation_tool="task",
            pin_roles=True,
        ),
        AdapterSpec(HarnessKind.CODEX, "Codex", base_args=("exec", "--json")),
        AdapterSpec(HarnessKind.CLAUDE, "Claude", base_args=("-p", "--output-format", "stream-json")),
        AdapterSpec(HarnessKind.CUSTOM, "Custom"),
    )
}
SUPPORTED = tuple(spec for spec in ADAPTERS.values() if spec.verified)
