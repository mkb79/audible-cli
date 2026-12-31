"""Audible spatial-audio licensing and DASH manifest handling."""

from __future__ import annotations

import pathlib
import re
import secrets
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx


PLAYER_UA = (
    "com.audible.playersdk.player/3.79.0 (Linux;Android 11) AndroidXMedia3/1.3.0"
)
DASH_NS = "{urn:mpeg:dash:schema:mpd:2011}"
CENC_NS = "{urn:mpeg:cenc:2013}"

SPATIAL_LICENSE_REQUEST = {
    "supported_media_features": {
        "drm_types": ["Widevine", "Adrm", "Mpeg"],
        # Ask for the E-AC-3 JOC rendition specifically: with "ac-4" in the
        # list Audible serves AC-4, which this pipeline does not handle.
        "codecs": ["ec+3"],
        "chapter_titles_type": "Tree",
    },
    "spatial": True,
    "consumption_type": "Download",
    "quality": "High",
    "response_groups": "content_reference,chapter_info,pdf_url,ad_insertion,narration_speed",
}


async def request_spatial_license(client, asin: str) -> dict:
    """Return the ``content_license`` for the spatial rendition of ``asin``."""
    headers = {
        "X-Amzn-RequestId": secrets.token_hex(20).upper(),
        "X-ADP-SW": "37801821",
        "X-ADP-Transport": "WIFI",
        "X-ADP-LTO": "120",
        "X-Device-Type-Id": "A2CZJZGLK2JJVM",
        "device_idiom": "phone",
    }
    response = await client.post(
        f"content/{asin}/licenserequest",
        body=dict(SPATIAL_LICENSE_REQUEST),
        headers=headers,
    )
    content_license = response["content_license"]
    if content_license.get("status_code") != "Granted":
        raise RuntimeError(f"license {content_license.get('status_code')}")
    if not (content_license.get("license_response") or "").startswith("http"):
        # a non-spatial title answers with a voucher instead of a manifest URL
        raise RuntimeError("no DASH manifest")
    if content_license.get("drm_type") != "Widevine":
        raise RuntimeError(f"unexpected drm_type {content_license.get('drm_type')}")
    if not content_license.get("license_response", "").startswith("http"):
        raise RuntimeError(
            "license_response is not a DASH manifest URL (non-spatial rendition?)"
        )
    return content_license


@dataclass
class Manifest:
    xml: str
    media_url: str
    pssh: str  # base64 Widevine PSSH
    duration_s: float
    codec: str
    sample_rate: int
    channels: int


def _duration(text: str) -> float:
    # ISO 8601 duration, e.g. PT53M52.672S
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", text)
    if not m:
        raise ValueError(f"bad MPD duration {text!r}")
    d, h, mi, s = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)


def fetch_manifest(url: str, client: httpx.Client | None = None) -> Manifest:
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    response = client.get(url, headers={"User-Agent": PLAYER_UA})
    response.raise_for_status()
    # The manifest is Audible's own response to an authenticated license URL,
    # not user-supplied input.
    root = ET.fromstring(response.text)  # noqa: S314
    pssh_nodes = [
        n.text.strip() for n in root.iter(f"{CENC_NS}pssh") if n.text and n.text.strip()
    ]
    if not pssh_nodes:
        raise RuntimeError("no PSSH in manifest")
    base = next(root.iter(f"{DASH_NS}BaseURL")).text.strip()
    media_url = str(httpx.URL(url).join(base))
    rep = next(root.iter(f"{DASH_NS}Representation"))
    return Manifest(
        xml=response.text,
        media_url=media_url,
        pssh=pssh_nodes[0],
        duration_s=_duration(root.get("mediaPresentationDuration", "PT0S")),
        codec=rep.get("codecs", ""),
        sample_rate=int(rep.get("audioSamplingRate", "0")),
        channels=len(list(root.iter(f"{DASH_NS}AudioChannelConfiguration"))),
    )


def media_size(url: str, client: httpx.Client | None = None) -> int:
    """Size of the media file a segment-base URL serves, for a progress bar."""
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    response = client.head(url, headers={"User-Agent": PLAYER_UA})
    response.raise_for_status()
    return int(response.headers.get("content-length", "0"))


def download_media(
    url: str, target: pathlib.Path, progress=None, client: httpx.Client | None = None
) -> int:
    """Stream the encrypted media file to ``target``; returns its size.

    Audible's segment-base URLs answer a plain GET with only the init segment
    and the ``sidx`` index (``206 bytes 0-N/total``). The media itself is
    served when asked for with ``Range: bytes=N+1-``, exactly like a DASH
    player does, so the two responses are concatenated.
    """
    client = client or httpx.Client(timeout=120, follow_redirects=True)
    headers = {"User-Agent": PLAYER_UA}
    done = 0
    total = 0
    with open(target, "wb") as f:
        with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            content_range = response.headers.get("content-range", "")
            total = (
                int(content_range.rsplit("/", 1)[1])
                if "/" in content_range
                else int(response.headers.get("content-length", "0"))
            )
            for chunk in response.iter_bytes(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
            first_end = (
                int(content_range.split("-")[1].split("/")[0])
                if "-" in content_range
                else done - 1
            )
        if first_end + 1 < total:
            request_headers = dict(headers, Range=f"bytes={first_end + 1}-{total - 1}")
            with client.stream("GET", url, headers=request_headers) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
    if total and done != total:
        raise RuntimeError(f"downloaded {done} of {total} bytes")
    return done
