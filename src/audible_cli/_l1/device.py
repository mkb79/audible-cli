"""Talk to the on-phone helper over adb (no APK: ``app_process`` + a DEX jar)."""

from __future__ import annotations

import hashlib
import json
import logging
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path


REMOTE_JAR = "/data/local/tmp/audible-l1.jar"
REMOTE_DIR = "/data/local/tmp/audible_l1"
SOCKET_NAME = "audible_l1_oracle"
logger = logging.getLogger("audible_cli._l1.device")
MAIN_CLASS = "audible.l1oracle.Main"


class L1DeviceError(RuntimeError):
    pass


class L1Device:
    """A Widevine L1 Android device reachable through adb.

    The helper is pushed once and started with ``adb shell``; the host then
    speaks newline-delimited JSON to it through ``adb forward``.
    """

    def __init__(self, serial: str | None = None, adb: str = "adb") -> None:
        self.adb = adb
        self.serial = serial or self._only_device()
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        self._file = None
        self._id = 0

    # -- adb plumbing -----------------------------------------------------
    def _only_device(self) -> str:
        out = subprocess.run(  # noqa: S603 (fixed argv, no shell)
            [self.adb, "devices"], capture_output=True, text=True, check=True
        ).stdout
        devices = [
            line.split()[0]
            for line in out.splitlines()[1:]
            if line.strip() and line.split()[1] == "device"
        ]
        if len(devices) != 1:
            raise L1DeviceError(
                "expected exactly one adb device, found "
                f"{len(devices)}: {devices}. Pass --device."
            )
        return devices[0]

    def run(self, *args: str, check: bool = True, binary: bool = False) -> bytes | str:
        cmd = [self.adb, "-s", self.serial, *args]
        proc = subprocess.run(cmd, capture_output=True, check=False)  # noqa: S603 (fixed argv, no shell)
        if check and proc.returncode != 0:
            raise L1DeviceError(
                f"{' '.join(args)} failed: {proc.stderr.decode(errors='replace').strip()}"
            )
        return proc.stdout if binary else proc.stdout.decode(errors="replace")

    def _remote_md5(self) -> str | None:
        """MD5 of the helper on the phone, or None when it is not there."""
        out = str(
            self.run("shell", f"md5sum {REMOTE_JAR} 2>/dev/null || true", check=False)
        ).strip()
        return out.split()[0] if out else None

    def push(self, local: Path | str, remote: str) -> None:
        self.run("push", str(local), remote)

    def pull(self, remote: str, local: Path | str) -> None:
        self.run("pull", remote, str(local))

    def shell(self, command: str) -> str:
        return self.run("shell", command)

    # -- helper lifecycle ---------------------------------------------------
    def start(self) -> dict:
        """Push the helper if needed, launch it and return its ``health`` reply.

        The helper jar is not shipped in git: it is built from the Java source
        on first use (and whenever the source changes) when running from a
        checkout, and shipped prebuilt in packages and standalone executables.
        """
        # Imported here, not at module level: the CLI imports this module, and
        # importing the build recipe that way would make
        # `python -m audible_cli._l1.build_jar` execute it twice.
        from .build_jar import JarBuildError, ensure_jar  # noqa: PLC0415

        try:
            jar: Path = ensure_jar(log=logger.info)
        except JarBuildError as e:
            raise L1DeviceError(str(e)) from e
        self.shell(f"mkdir -p {REMOTE_DIR}")
        remote_md5 = self._remote_md5()
        local_md5 = hashlib.md5(jar.read_bytes(), usedforsecurity=False).hexdigest()
        if remote_md5 != local_md5:
            self.push(jar, REMOTE_JAR)
        self._proc = subprocess.Popen(  # noqa: S603 (fixed argv, no shell)
            [
                self.adb,
                "-s",
                self.serial,
                "shell",
                f"CLASSPATH={REMOTE_JAR} app_process /system/bin {MAIN_CLASS}",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # adb accepts the local TCP connection before the device side is
        # ready, so wait until the helper's abstract socket actually exists.
        deadline = time.monotonic() + 20
        while True:
            listening = self.shell(
                f"grep -c '@{SOCKET_NAME}' /proc/net/unix || true"
            ).strip()
            if listening not in ("", "0"):
                break
            if self._proc.poll() is not None:
                err = self._proc.stderr.read().decode(errors="replace")
                raise L1DeviceError(f"helper exited early: {err[-500:]}")
            if time.monotonic() > deadline:
                raise L1DeviceError("helper did not start listening within 20s")
            time.sleep(0.3)
        port = self.run("forward", "tcp:0", f"localabstract:{SOCKET_NAME}").strip()
        self._sock = socket.create_connection(("127.0.0.1", int(port)), timeout=10)
        self._sock.settimeout(900)
        self._file = self._sock.makefile("rw", encoding="utf-8", newline="\n")
        self.port = int(port)
        return self.call("health")

    def close(self) -> None:
        try:
            if self._file is not None:
                self.call("quit")
        except Exception as e:  # the helper may already be gone; closing is best effort
            logger.debug("quit failed: %s", e)
        for closer in (self._file, self._sock):
            try:
                if closer is not None:
                    closer.close()
            except Exception as e:
                logger.debug("close failed: %s", e)
        if self._proc is not None:
            try:
                self._proc.wait(timeout=3)
            except Exception:
                self._proc.kill()
        try:
            self.run("forward", "--remove", f"tcp:{self.port}")
        except Exception as e:
            logger.debug("removing forward failed: %s", e)

    def __enter__(self) -> L1Device:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- protocol -------------------------------------------------------------
    def call(self, cmd: str, on_event: Callable[[dict], None] | None = None, **kwargs):
        if self._file is None:
            raise L1DeviceError("helper not started")
        self._id += 1
        request = {"id": self._id, "cmd": cmd, **kwargs}
        self._file.write(json.dumps(request) + "\n")
        self._file.flush()
        while True:
            line = self._file.readline()
            if not line:
                err = (
                    self._proc.stderr.read().decode(errors="replace")
                    if self._proc
                    else ""
                )
                raise L1DeviceError(f"helper closed the connection: {err[-500:]}")
            message = json.loads(line)
            if "event" in message:
                if on_event is not None:
                    on_event(message)
                continue
            if not message.get("ok"):
                detail = message.get("error", {})
                raise L1DeviceError(detail.get("error", str(message)))
            return message["result"]
