"""The build hook ships the Android helper in sdists and wheels."""

from __future__ import annotations

import sys
import tomllib
import types
from pathlib import Path

import pytest


pytest.importorskip("hatchling")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hatch_build


class FakeError(Exception):
    pass


class FakeApp:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def display_info(self, message: str) -> None:
        self.messages.append(("info", message))

    def display_warning(self, message: str) -> None:
        self.messages.append(("warning", message))


def _hook(target: str, app: FakeApp | None = None):
    return hatch_build.CustomBuildHook(
        root=str(Path(hatch_build.__file__).parent),
        config={},
        build_config=None,
        metadata=None,
        directory="",
        target_name=target,
        app=app,
    )


def _fake_build_module(fail: Exception | None = None):
    module = types.SimpleNamespace(JarBuildError=FakeError, builds=0)

    def build(force=False, log=print):
        module.builds += 1
        if fail is not None:
            raise fail
        log("built")

    module.build = build
    return module


def test_wheel_builds_the_helper_and_includes_it(monkeypatch):
    module = _fake_build_module()
    monkeypatch.setattr(hatch_build, "_load_build_module", lambda: module)
    app = FakeApp()
    build_data: dict = {"artifacts": []}
    _hook("wheel", app).initialize("standard", build_data)
    assert module.builds == 1
    assert build_data["artifacts"] == [hatch_build.JAR]
    assert app.messages == [("info", "built")]


def test_editable_install_leaves_the_build_to_run_time(monkeypatch):
    monkeypatch.setattr(
        hatch_build,
        "_load_build_module",
        lambda: pytest.fail("an editable install must not need a JDK"),
    )
    build_data: dict = {"artifacts": []}
    _hook("editable").initialize("editable", build_data)
    assert build_data["artifacts"] == []


def test_wheel_fails_loudly_without_tools(monkeypatch):
    monkeypatch.setattr(
        hatch_build,
        "_load_build_module",
        lambda: _fake_build_module(FakeError("no JDK")),
    )
    monkeypatch.delenv(hatch_build.SKIP_ENV, raising=False)
    with pytest.raises(FakeError, match="no JDK"):
        _hook("wheel").initialize("standard", {"artifacts": []})


def test_sdist_warns_and_ships_the_source_only(monkeypatch):
    monkeypatch.setattr(
        hatch_build,
        "_load_build_module",
        lambda: _fake_build_module(FakeError("no JDK")),
    )
    monkeypatch.delenv(hatch_build.SKIP_ENV, raising=False)
    app = FakeApp()
    build_data: dict = {"artifacts": []}
    _hook("sdist", app).initialize("standard", build_data)
    assert build_data["artifacts"] == []
    assert len(app.messages) == 1 and "without the Android helper" in app.messages[0][1]


def test_skip_env_builds_without_the_helper(monkeypatch):
    monkeypatch.setattr(
        hatch_build,
        "_load_build_module",
        lambda: _fake_build_module(FakeError("no JDK")),
    )
    monkeypatch.setenv(hatch_build.SKIP_ENV, "1")
    app = FakeApp()
    build_data: dict = {"artifacts": []}
    _hook("wheel", app).initialize("standard", build_data)
    assert build_data["artifacts"] == []
    assert hatch_build.SKIP_ENV in app.messages[0][1]


def test_sdist_ships_the_build_recipe():
    pyproject = tomllib.loads(
        (Path(hatch_build.__file__).parent / "pyproject.toml").read_text()
    )
    assert (
        "hatch_build.py"
        in pyproject["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    )
    assert "custom" in pyproject["tool"]["hatch"]["build"]["hooks"]
