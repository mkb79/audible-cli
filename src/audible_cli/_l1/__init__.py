"""Offload Widevine L1 decryption of spatial audio to an Android device.

The content key never leaves the phone's TEE. The device runs a tiny helper
(``audible-l1.jar``, started through ``adb shell`` + ``app_process``, no APK)
that drives ``MediaDrm`` for the license, and ``MediaCodec`` + ``MediaCrypto``
for the AES-CTR decrypt, handing the plaintext to the AOSP passthrough decoder
``OMX.google.raw.decoder`` so the E-AC-3 JOC bitstream is emitted undecoded.
"""

from .dash import Manifest, fetch_manifest, request_spatial_license
from .device import L1Device, L1DeviceError
from .mp4 import CencMp4, parse_cenc_mp4, remux_clear


__all__ = [
    "CencMp4",
    "L1Device",
    "L1DeviceError",
    "Manifest",
    "fetch_manifest",
    "parse_cenc_mp4",
    "remux_clear",
    "request_spatial_license",
]
