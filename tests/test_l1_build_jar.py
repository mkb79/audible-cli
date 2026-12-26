"""The Android helper jar is built from source, never shipped in git."""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import zipfile

import pytest

from audible_cli._l1 import build_jar


def _has_jdk() -> bool:
    try:
        build_jar._find_javac()
    except build_jar.JarBuildError:
        return False
    return True


def test_the_jar_is_not_tracked_by_git():
    git = shutil.which("git")
    if git is None or not (pathlib.Path(build_jar.HERE) / "../../../.git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.run(  # noqa: S603 (fixed argv, no shell)
        [git, "ls-files", "src/audible_cli/_l1"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not [p for p in tracked if p.endswith(".jar")], tracked
    assert "src/audible_cli/_l1/java/audible/l1oracle/Main.java" in tracked


def test_source_digest_tracks_sources_and_the_recipe(tmp_path, monkeypatch):
    a, b = tmp_path / "a.java", tmp_path / "b.java"
    a.write_text("class A {}")
    b.write_text("class B {}")
    monkeypatch.setattr(build_jar, "_source_files", lambda: [a, b])
    first = build_jar.source_digest()
    assert first == build_jar.source_digest()
    b.write_text("class B { int x; }")
    assert build_jar.source_digest() != first


def test_jar_records_the_digest_it_was_built_from(tmp_path):
    jar = tmp_path / "audible-l1.jar"
    with zipfile.ZipFile(jar, "w") as zf:
        zf.writestr("classes.dex", b"dex")
        zf.comment = b"abc123"
    assert build_jar._jar_digest(jar) == "abc123"
    assert build_jar._jar_digest(tmp_path / "missing.jar") is None
    (tmp_path / "bad.jar").write_bytes(b"not a zip")
    assert build_jar._jar_digest(tmp_path / "bad.jar") is None


def test_ensure_jar_builds_when_missing_or_stale(tmp_path, monkeypatch):
    jar = tmp_path / "audible-l1.jar"
    calls = []
    monkeypatch.setattr(build_jar, "JAR", jar)
    monkeypatch.setattr(build_jar, "needs_build", lambda: not jar.exists())

    def fake_build(force=False, log=print):
        calls.append(force)
        jar.write_bytes(b"jar")

    monkeypatch.setattr(build_jar, "build", fake_build)
    assert build_jar.ensure_jar(log=lambda *a: None) == jar
    assert calls == [False]
    # present and current: no rebuild
    build_jar.ensure_jar(log=lambda *a: None)
    assert calls == [False]
    # stale again (source changed): rebuilt
    monkeypatch.setattr(build_jar, "needs_build", lambda: True)
    build_jar.ensure_jar(log=lambda *a: None)
    assert calls == [False, False]


def test_ensure_jar_in_a_standalone_executable(tmp_path, monkeypatch):
    jar = tmp_path / "audible-l1.jar"
    monkeypatch.setattr(build_jar, "JAR", jar)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(build_jar, "build", lambda **kw: pytest.fail("must not build"))
    with pytest.raises(build_jar.JarBuildError, match="standalone executable"):
        build_jar.ensure_jar()
    jar.write_bytes(b"jar")
    assert build_jar.ensure_jar() == jar


def test_missing_tools_give_instructions(monkeypatch):
    monkeypatch.setattr(build_jar, "_which", lambda name: None)
    monkeypatch.setenv("JAVA_HOME", "")
    with pytest.raises(build_jar.JarBuildError, match="JDK"):
        build_jar._find_javac()
    monkeypatch.setattr(build_jar, "_sdk_dirs", lambda: [])
    monkeypatch.setenv(build_jar.NO_DOWNLOAD_ENV, "1")
    monkeypatch.setenv(build_jar.R8_JAR_ENV, "")
    with pytest.raises(build_jar.JarBuildError, match="DEX compiler"):
        build_jar._find_d8()


@pytest.mark.skipif(not _has_jdk(), reason="needs a JDK")
def test_build_produces_a_working_jar(tmp_path, monkeypatch):
    jar = tmp_path / "audible-l1.jar"
    monkeypatch.setattr(build_jar, "JAR", jar)
    try:
        build_jar.build(log=lambda *a: None)
    except build_jar.JarBuildError as e:
        if "DEX compiler" in str(e) and shutil.which("dx") is None:
            pytest.skip(f"no DEX compiler on this machine: {e}")
        raise
    with zipfile.ZipFile(jar) as zf:
        assert zf.namelist() == ["classes.dex"]
        dex = zf.read("classes.dex")
        assert dex[:4] == b"dex\n"
        assert zf.comment.decode("ascii") == build_jar.source_digest()
    monkeypatch.setattr(build_jar, "needs_build", build_jar.needs_build)
    assert not build_jar.needs_build()


def test_stubs_stay_out_of_the_dex():
    # The helper must reference the real framework classes on the phone; the
    # compile-time stand-ins are compiled to a separate directory first.
    source = pathlib.Path(build_jar.__file__).read_text()
    assert "stub_classes, app_classes" in source
