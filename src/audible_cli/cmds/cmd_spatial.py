"""Archive spatial audio (Dolby Atmos / E-AC-3 JOC) titles.

Audible delivers spatial titles as Widevine-licensed DASH/CENC. The content
key only ever exists inside a Widevine L1 trusted execution environment, so
this command offloads the decryption to an Android phone with L1 Widevine
connected over adb (USB). The phone runs a tiny helper through ``app_process``
(nothing is installed, no root), obtains a license with its own CDM and
decrypts the E-AC-3 bitstream *undecoded*. The result is a lossless,
unencrypted copy of the original stream in its original container structure.
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
import shutil
import tempfile

import click

from .._l1 import (
    L1Device,
    L1DeviceError,
    fetch_manifest,
    parse_cenc_mp4,
    remux_clear,
    request_spatial_license,
)
from .._l1.dash import download_media
from ..decorators import pass_client
from ..models import Library
from ..progress import docked_progress, take_progressbar


logger = logging.getLogger("audible_cli.cmds.cmd_spatial")

EAC3_SYNC = b"\x0b\x77"
REMOTE_DIR = "/data/local/tmp/audible_l1"


@click.command("spatial")
@click.argument("asins", nargs=-1)
@click.option(
    "--device",
    "-d",
    "serial",
    default=None,
    help="adb serial of the Widevine L1 Android device (default: the only connected device).",
)
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(file_okay=False, path_type=pathlib.Path),
    default=pathlib.Path("."),
    show_default="current directory",
    help="Where to store the archived files.",
)
@click.option(
    "--all",
    "archive_all",
    is_flag=True,
    help="Archive every spatial title in the library.",
)
@click.option(
    "--chunk-frames",
    default=10,
    show_default=True,
    help="E-AC-3 frames decrypted per oracle call (bounded by the 32 KiB passthrough buffer).",
)
@click.option(
    "--raw-only",
    is_flag=True,
    help="Keep only the raw .ec3 elementary stream (no remux).",
)
@click.option(
    "--keep-encrypted",
    is_flag=True,
    help="Keep the downloaded encrypted media next to the output.",
)
@click.option("--overwrite", is_flag=True, help="Overwrite existing output files.")
@click.option(
    "--check-device",
    is_flag=True,
    help="Only connect to the device and report its Widevine status.",
)
@click.option("--no-progress", is_flag=True, help="Do not show progress bars.")
@pass_client
async def cli(  # noqa: PLR0917 (click callback)
    client,
    asins,
    serial,
    output_dir,
    archive_all,
    chunk_frames,
    raw_only,
    keep_encrypted,
    overwrite,
    check_device,
    no_progress,
):
    """Archive spatial audio titles by decrypting on a Widevine L1 Android device.

    The phone needs genuine Widevine L1 that the license server accepts, USB
    debugging enabled, and a license that does not require a secure decoder.
    The same helper runs unmodified on Android 5.1 and Android 10.
    """
    try:
        device = L1Device(serial)
        health = device.start()
    except L1DeviceError as e:
        raise click.ClickException(str(e)) from e
    show_progress = not no_progress
    try:
        click.echo(
            f"Device {device.serial}: Widevine {health.get('securityLevel')} "
            f"(CDM {health.get('version')}, {health.get('vendor')})"
        )
        if check_device:
            return
        if health.get("securityLevel") != "L1":
            raise click.ClickException("device does not report Widevine L1")
        if archive_all:
            # The library API has no reliable spatial flag, so every title is
            # probed with a spatial license request and skipped when Audible
            # does not answer with a Widevine DASH manifest.
            library = await Library.from_api(client)
            asins = tuple(item.asin for item in library if not item.is_parent_podcast)
            click.echo(f"probing {len(asins)} library titles for spatial renditions")
        if not asins:
            raise click.ClickException("no ASINs given (pass ASINs or use --all)")
        output_dir.mkdir(parents=True, exist_ok=True)
        failures = 0
        for asin in asins:
            try:
                with docked_progress(1, enabled=show_progress):
                    await archive_title(
                        client,
                        device,
                        asin,
                        output_dir,
                        chunk_frames,
                        raw_only,
                        keep_encrypted,
                        overwrite,
                    )
            except NotSpatial as e:
                click.echo(f"[{asin}] {e}")
            except Exception as e:  # keep going with the rest of the library
                failures += 1
                logger.exception("archiving %s failed", asin)
                click.echo(f"[{asin}] FAILED: {e}", err=True)
        if failures:
            raise click.ClickException(f"{failures} title(s) failed")
    finally:
        device.close()


class NotSpatial(Exception):
    """The title has no Widevine DASH (spatial) rendition."""


async def archive_title(  # noqa: PLR0917
    client, device, asin, output_dir, chunk_frames, raw_only, keep_encrypted, overwrite
) -> None:
    """Archive one title. Runs inside a one-row ``docked_progress`` block."""
    library = await Library.from_api(client, asins=asin)
    item = next((i for i in library if i.asin == asin), None)
    title = item.full_title if item else asin
    base = item.create_base_filename("asin_ascii") if item else asin

    target = output_dir / f"{base}.mp4"
    raw_target = output_dir / f"{base}.ec3"
    if not overwrite and (target.exists() or (raw_only and raw_target.exists())):
        click.echo(f"[{asin}] {target.name} already exists, skipping (use --overwrite)")
        return

    click.echo(f"[{asin}] requesting spatial license")
    try:
        content_license = await request_spatial_license(client, asin)
    except RuntimeError as e:
        raise NotSpatial(f"no spatial rendition ({e})") from e
    manifest = fetch_manifest(content_license["license_response"])
    chapters = (content_license.get("content_metadata") or {}).get("chapter_info") or {}
    click.echo(
        f"[{asin}] {title}: codec {manifest.codec}, {manifest.duration_s / 60:.1f} min"
    )

    with tempfile.TemporaryDirectory(prefix="audible-spatial-") as tmp_name:
        tmp = pathlib.Path(tmp_name)
        encrypted = tmp / "encrypted.mp4"
        bar = take_progressbar(encrypted, 0)
        shown = [0]

        def downloaded(done: int, total: int) -> None:
            if bar is not None and total and not bar._total:
                bar._total = total
            if bar is not None:
                bar.update(done - shown[0])
            shown[0] = done

        size = download_media(manifest.media_url, encrypted, progress=downloaded)
        if bar is not None:
            bar.close()
        data = encrypted.read_bytes()
        mp4 = parse_cenc_mp4(data)
        if not mp4.continuous_counter():
            raise click.ClickException(
                "sample IVs are not a continuous AES-CTR counter"
            )
        frame_size = mp4.frame_size
        frames = len(mp4.samples)
        click.echo(
            f"[{asin}] {size / 1e6:.1f} MB, {frames} frames x {frame_size} B, KID {mp4.key_id}"
        )

        click.echo(f"[{asin}] licensing on device")
        challenge = device.call("challenge", pssh=manifest.pssh)
        license_response = await client.post(
            f"content/{asin}/drmlicense",
            body={
                "consumption_type": "Download",
                "drm_type": "Widevine",
                "tenant_id": "Audible",
                "licenseChallenge": challenge["challenge"],
            },
        )
        key_status = device.call("response", response=license_response["license"])[
            "keyStatus"
        ]
        if key_status.get("PlayAllowed") != "True":
            raise click.ClickException(f"license not playable: {key_status}")

        remote_in = f"{REMOTE_DIR}/{asin}.mp4"
        remote_out = f"{REMOTE_DIR}/{asin}.ec3"
        click.echo(f"[{asin}] pushing {size / 1e6:.0f} MB to the device")
        device.push(encrypted, remote_in)
        bar = take_progressbar(encrypted, frames)
        shown = [0]

        def decrypted(event: dict) -> None:
            if bar is not None:
                bar.update(event["frames"] - shown[0])
            shown[0] = event["frames"]

        result = device.call(
            "decrypt",
            path=remote_in,
            output=remote_out,
            keyId=mp4.key_id,
            iv0=f"{mp4.samples[0].iv:032x}",
            frameSize=frame_size,
            chunkFrames=chunk_frames,
            frameCount=frames,
            startFrame=0,
            runs=mp4.runs(),
            on_event=decrypted,
        )
        if bar is not None:
            bar.update(frames - shown[0])
            bar.close()
        plain_file = tmp / "plain.ec3"
        click.echo(f"[{asin}] pulling the decrypted stream")
        device.pull(remote_out, plain_file)
        device.shell(f"rm -f {remote_in} {remote_out}")
        if result["syncBad"] or result["errors"]:
            raise click.ClickException(
                f"device reported {result['syncBad']} bad frames and {result['errors']} errors"
            )

        plain = plain_file.read_bytes()
        if len(plain) != frames * frame_size:
            raise click.ClickException(
                f"plaintext is {len(plain)} bytes, expected {frames * frame_size}"
            )
        bad = sum(
            1 for i in range(0, len(plain), frame_size) if plain[i : i + 2] != EAC3_SYNC
        )
        if bad:
            raise click.ClickException(
                f"{bad} of {frames} frames lack the E-AC-3 syncword"
            )
        click.echo(
            f"[{asin}] decrypted on device in {result['elapsedMs'] / 1000:.0f}s; "
            f"{frames}/{frames} frames valid"
        )

        if raw_only:
            raw_target.write_bytes(plain)
            output = raw_target
        else:
            target.write_bytes(remux_clear(data, plain, frame_size))
            output = target
        if keep_encrypted:
            shutil.copy(encrypted, output_dir / f"{base}.encrypted.mp4")
        (output_dir / f"{base}.spatial.json").write_text(
            json.dumps(
                {
                    "asin": asin,
                    "title": title,
                    "codec": manifest.codec,
                    "duration_s": manifest.duration_s,
                    "frame_size": frame_size,
                    "frames": frames,
                    "kid": mp4.key_id,
                    "md5_ec3": hashlib.md5(plain, usedforsecurity=False).hexdigest(),
                    "output": output.name,
                    "chapters": chapters,
                },
                indent=2,
            )
        )
        click.echo(f"[{asin}] wrote {output}")
