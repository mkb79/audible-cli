"""Hatch build hook: build the Android helper jar into the package.

The hook runs for source distributions and wheels. It skips editable installs.
Set ``AUDIBLE_L1_SKIP_JAR=1`` to build without the helper.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


ROOT = pathlib.Path(__file__).parent
JAR = "src/audible_cli/_l1/audible-l1.jar"
BUILD_MODULE = ROOT / "src" / "audible_cli" / "_l1" / "build_jar.py"
SKIP_ENV = "AUDIBLE_L1_SKIP_JAR"


def _load_build_module() -> Any:
    # The package is not importable yet while it is being built, so the
    # build recipe is loaded from its file.
    spec = importlib.util.spec_from_file_location(
        "audible_cli_l1_build_jar", BUILD_MODULE
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the build recipe {BUILD_MODULE}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CustomBuildHook(BuildHookInterface):
    """Builds the Android helper jar and includes it in sdists and wheels."""

    PLUGIN_NAME = "custom"

    def _say(self, level: str, message: str) -> None:
        # The application object is optional when the hook is driven directly.
        if self.app is not None:
            getattr(self.app, f"display_{level}")(message)
        else:
            print(message)

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable" or self.target_name == "editable":
            return
        build_jar = _load_build_module()
        try:
            build_jar.build(log=lambda message: self._say("info", message))
        except build_jar.JarBuildError as e:
            if os.environ.get(SKIP_ENV) == "1":
                self._say(
                    "warning",
                    f"{SKIP_ENV} is set: building without the Android helper ({e})",
                )
                return
            if self.target_name == "sdist":
                # The sdist carries the source; the wheel built from it will
                # try again, which is the place where the helper is required.
                self._say(
                    "warning", f"building the sdist without the Android helper: {e}"
                )
                return
            raise
        build_data["artifacts"].append(JAR)
