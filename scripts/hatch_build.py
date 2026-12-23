"""Ship Vite output in both release distributions without modifying the source tree."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        web = Path(self.root, "web", "dist")
        if version == "editable" or not (web / "index.html").is_file():
            return
        destination = "ez_bench/_web" if self.target_name == "wheel" else "web/dist"
        build_data["force_include"][str(web)] = destination
