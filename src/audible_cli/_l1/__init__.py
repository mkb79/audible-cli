"""Offload Widevine L1 decryption of spatial audio to an Android device.

The content key never leaves the phone's TEE. The device runs a tiny helper
(``audible-l1.jar``, started through ``adb shell`` + ``app_process``, no APK)
that drives ``MediaDrm`` for the license, and ``MediaCodec`` + ``MediaCrypto``
for the AES-CTR decrypt, handing the plaintext to the AOSP passthrough decoder
``OMX.google.raw.decoder`` so the E-AC-3 JOC bitstream is emitted undecoded.

The helper is distributed as Java source (``java/`` plus compile-time stand-ins
in ``stubs/``) and built by ``build_jar`` when a package is built or, for a
checkout, the first time it is needed.
"""

from __future__ import annotations

from typing import Any


# Resolved on first use so that ``python -m audible_cli._l1.build_jar`` does
# not import (and then execute) the module twice.
_EXPORTS = {
    "CencMp4": "mp4",
    "L1Device": "device",
    "L1DeviceError": "device",
    "Manifest": "dash",
    "fetch_manifest": "dash",
    "parse_cenc_mp4": "mp4",
    "remux_clear": "mp4",
    "request_spatial_license": "dash",
}


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        from importlib import import_module  # noqa: PLC0415 (lazy export)

        return getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = list(_EXPORTS)
