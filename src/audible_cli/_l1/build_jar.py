"""Build the on-phone helper (``audible-l1.jar``) from the Java source in this directory.

Only the source is distributed. The jar is produced

- when a package (wheel or sdist) is built, by ``hatch_build.py`` at the
  project root, and included in it;
- on demand at run time, when the jar is missing or no longer matches the
  source (``ensure_jar``), which is the case for a git checkout;
- explicitly, with ``python -m audible_cli._l1.build_jar`` (needed before
  PyInstaller builds a standalone executable, see the Build workflow).

Requirements: a JDK (``javac`` and ``java``) and a DEX compiler, found in this
order: the ``D8`` environment variable (a ``d8`` launcher or an ``r8.jar``),
an Android SDK's build-tools (``d8``, or the legacy ``dx``), ``d8`` on the
``PATH``, the ``R8_JAR`` environment variable, or finally R8 downloaded from
Google Maven into a cache directory (disable with ``AUDIBLE_L1_NO_DOWNLOAD=1``).
The Android platform jar is not needed: the helper is compiled against the
compile-time stand-ins in ``stubs/``.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


HERE = pathlib.Path(__file__).resolve().parent
JAR = HERE / "audible-l1.jar"
JAVA_DIR = HERE / "java"
STUB_DIR = HERE / "stubs"
MAIN_SOURCE = JAVA_DIR / "audible" / "l1oracle" / "Main.java"
PACKAGE = "audible/l1oracle"

R8_VERSION = "8.5.35"
R8_URL = (
    "https://dl.google.com/dl/android/maven2/com/android/tools/r8/"
    f"{R8_VERSION}/r8-{R8_VERSION}.jar"
)
NO_DOWNLOAD_ENV = "AUDIBLE_L1_NO_DOWNLOAD"
R8_JAR_ENV = "R8_JAR"
D8_ENV = "D8"


class JarBuildError(RuntimeError):
    """The helper jar could not be built (missing tools or a compiler error)."""


# ----------------------------------------------------------------- source hash


def _source_files() -> list[pathlib.Path]:
    files = [p for root in (JAVA_DIR, STUB_DIR) for p in sorted(root.rglob("*.java"))]
    return [*files, pathlib.Path(__file__).resolve()]


def source_digest() -> str:
    """SHA-256 over every input of the build (and the build recipe itself)."""
    h = hashlib.sha256()
    for path in _source_files():
        try:
            name = path.relative_to(HERE).as_posix()
        except ValueError:
            name = path.name
        h.update(name.encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:32]


def _jar_digest(jar: pathlib.Path) -> str | None:
    """The source digest a jar was built from, kept as its zip comment."""
    try:
        with zipfile.ZipFile(jar) as zf:
            return zf.comment.decode("ascii")
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        return None


def needs_build() -> bool:
    return not JAR.is_file() or _jar_digest(JAR) != source_digest()


# ----------------------------------------------------------------- tool lookup


def _which(name: str) -> str | None:
    return shutil.which(name)


def _find_javac() -> str:
    candidates = []
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(
            pathlib.Path(java_home)
            / "bin"
            / ("javac.exe" if os.name == "nt" else "javac")
        )
    found = _which("javac")
    if found:
        candidates.append(pathlib.Path(found))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise JarBuildError(
        "no JDK found: 'javac' is missing. Install a JDK (or set JAVA_HOME) to build the "
        "Android helper. This is only needed when the helper is built, not when it runs."
    )


def _java_for(javac: str) -> str:
    java = pathlib.Path(javac).with_name("java.exe" if os.name == "nt" else "java")
    return str(java) if java.is_file() else (_which("java") or "java")


def _sdk_dirs() -> list[pathlib.Path]:
    roots: list[pathlib.Path] = []
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            roots.append(pathlib.Path(os.environ[var]))
    roots += [
        pathlib.Path.home() / "Android" / "Sdk",
        pathlib.Path.home() / "Library" / "Android" / "sdk",
        pathlib.Path("/opt/android-sdk"),
        pathlib.Path("/usr/lib/android-sdk"),
        pathlib.Path("/usr/local/lib/android/sdk"),
        pathlib.Path("C:/Android/android-sdk"),
        pathlib.Path(os.environ.get("LOCALAPPDATA", "C:/Users/Default/AppData/Local"))
        / "Android/Sdk",
    ]
    return roots


def _version_key(path: pathlib.Path) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in path.parent.name.split("."))
    except ValueError:
        return (0,)


def _find_d8() -> tuple[list[str], str]:  # noqa: PLR0911 (one return per lookup)
    """Return the command prefix that turns class files into a DEX, and its kind."""
    explicit = os.environ.get(D8_ENV)
    if explicit:
        p = pathlib.Path(explicit)
        if p.suffix == ".jar":
            return ["java", "-cp", str(p), "com.android.tools.r8.D8"], "r8"
        return [str(p)], "d8"
    launcher = "d8.bat" if os.name == "nt" else "d8"
    for root in _sdk_dirs():
        tools = root / "build-tools"
        if not tools.is_dir():
            continue
        for version in sorted(tools.iterdir(), key=_version_key, reverse=True):
            d8 = version / launcher
            if d8.is_file():
                return [str(d8)], "d8"
            dx = version / ("dx.bat" if os.name == "nt" else "dx")
            if dx.is_file():
                return [str(dx)], "dx"
    found = _which("d8")
    if found:
        return [found], "d8"
    found = _which("dx")
    if found:
        return [found], "dx"
    r8 = os.environ.get(R8_JAR_ENV)
    if r8:
        return ["java", "-cp", r8, "com.android.tools.r8.D8"], "r8"
    r8 = _download_r8()
    if r8:
        return ["java", "-cp", str(r8), "com.android.tools.r8.D8"], "r8"
    raise JarBuildError(
        "no DEX compiler found: set D8 to an Android SDK 'd8' launcher or an r8.jar, "
        "install Android SDK build-tools, or allow downloading R8 "
        f"(unset {NO_DOWNLOAD_ENV})."
    )


def _r8_cache_path() -> pathlib.Path:
    cache = pathlib.Path(
        os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache")
    )
    return cache / "audible-cli" / f"r8-{R8_VERSION}.jar"


def _download_r8() -> pathlib.Path | None:
    if os.environ.get(NO_DOWNLOAD_ENV):
        return None
    target = _r8_cache_path()
    if target.is_file() and target.stat().st_size > 1_000_000:
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with (
            urllib.request.urlopen(R8_URL, timeout=120) as response,  # noqa: S310 (fixed https URL)
            tempfile.NamedTemporaryFile(
                dir=target.parent, delete=False, suffix=".part"
            ) as out,
        ):
            shutil.copyfileobj(response, out)
            temp = pathlib.Path(out.name)
        if temp.stat().st_size < 1_000_000:
            raise OSError(f"downloaded file is only {temp.stat().st_size} bytes")
        temp.replace(target)
        return target
    except (OSError, ValueError) as e:
        raise JarBuildError(
            f"could not download R8 from {R8_URL}: {e}. Install Android SDK build-tools "
            f"or point {R8_JAR_ENV} at an r8.jar."
        ) from e


# ----------------------------------------------------------------- build


def _run(cmd: list[str], cwd: pathlib.Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)  # noqa: S603 (fixed argv, no shell)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise JarBuildError(
            f"{pathlib.Path(cmd[0]).name} failed ({proc.returncode}):\n{detail}"
        )


def build(force: bool = False, log=print) -> pathlib.Path:
    """Compile the helper and write ``audible-l1.jar`` next to this file."""
    digest = source_digest()
    if not force and JAR.is_file() and _jar_digest(JAR) == digest:
        return JAR
    javac = _find_javac()
    dex_cmd, kind = _find_d8()
    with tempfile.TemporaryDirectory(prefix="audible-l1-") as tmp_name:
        tmp = pathlib.Path(tmp_name)
        stub_classes, app_classes, dex_dir = tmp / "stubs", tmp / "app", tmp / "dex"
        for d in (stub_classes, app_classes, dex_dir):
            d.mkdir()
        stubs = sorted(str(p) for p in STUB_DIR.rglob("*.java"))
        _run(
            [
                javac,
                "-source",
                "8",
                "-target",
                "8",
                "-Xlint:-options",
                "-nowarn",
                "-d",
                str(stub_classes),
                *stubs,
            ]
        )
        _run(
            [
                javac,
                "-source",
                "8",
                "-target",
                "8",
                "-Xlint:-options",
                "-nowarn",
                "-classpath",
                str(stub_classes),
                "-d",
                str(app_classes),
                str(MAIN_SOURCE),
            ]
        )
        classes = sorted(str(p) for p in (app_classes / PACKAGE).glob("*.class"))
        if not classes:
            raise JarBuildError("javac produced no class files")
        if kind == "dx":
            # dx derives class names from paths relative to the directory argument
            _run(
                [
                    *dex_cmd,
                    "--dex",
                    f"--output={dex_dir / 'classes.dex'}",
                    str(app_classes),
                ]
            )
        else:
            _run([*dex_cmd, "--min-api", "21", "--output", str(dex_dir), *classes])
        dex = dex_dir / "classes.dex"
        if not dex.is_file():
            raise JarBuildError("the DEX compiler produced no classes.dex")
        temp_jar = tmp / JAR.name
        with zipfile.ZipFile(temp_jar, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(dex, "classes.dex")
            zf.comment = digest.encode("ascii")
        temp_jar.replace(JAR)
    log(f"built {JAR} ({JAR.stat().st_size} bytes, source {digest[:12]}, {kind})")
    return JAR


def ensure_jar(log=print) -> pathlib.Path:
    """The helper jar, built first when it is missing or out of date.

    A standalone executable (PyInstaller) carries the jar as packaged data and
    has no use for a build step, so there the file must simply be present.
    """
    if getattr(sys, "frozen", False):
        if JAR.is_file():
            return JAR
        raise JarBuildError(
            f"this standalone executable was built without {JAR.name}; build the helper "
            "before running PyInstaller (python -m audible_cli._l1.build_jar)"
        )
    if needs_build():
        build(log=log)
    return JAR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the Android helper jar from source."
    )
    parser.add_argument(
        "--force", action="store_true", help="rebuild even if up to date"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="only report whether the jar is missing or out of date",
    )
    parser.add_argument("--quiet", action="store_true", help="do not print the result")
    args = parser.parse_args(argv)
    log = (lambda *a, **k: None) if args.quiet else print
    try:
        if args.check:
            print("up to date" if not needs_build() else "missing or out of date")
            return 1 if needs_build() else 0
        build(force=args.force, log=log)
    except JarBuildError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
