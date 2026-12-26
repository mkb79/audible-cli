import asyncio
import asyncio.log
import asyncio.sslproto
import glob
import hashlib
import json
import logging
import pathlib
import tempfile
import threading
from datetime import UTC, datetime

import aiofiles
import click
import httpx
import questionary
from audible.exceptions import NotFoundError

from .._dialog import selection_output
from .._l1 import (
    L1Device,
    L1DeviceError,
    fetch_manifest,
    parse_cenc_mp4,
    remux_clear,
    request_spatial_license,
)
from .._l1.dash import download_media, media_size
from .._l1.device import REMOTE_DIR
from ..constants import (
    AAX_CONTENT_TYPES,
    AAXC_CONTENT_TYPES,
    API_CHAPTER_TYPES,
    CLI_CHAPTER_TYPE_CONFIG,
    QUALITIES,
)
from ..decorators import (
    bunch_size_option,
    end_date_option,
    pass_client,
    pass_session,
    start_date_option,
    timeout_option,
)
from ..downloader import Downloader as NewDownloader
from ..downloader import Status
from ..exceptions import (
    AudibleCliException,
    DirectoryDoesNotExists,
    DownloadUrlExpired,
    LicenseDenied,
    NotDownloadableAsAAX,
    VoucherNeedRefresh,
)
from ..models import Library
from ..progress import (
    advance_summary,
    docked_progress,
    grow_summary_total,
    take_progressbar,
)
from ..utils import Downloader, datetime_type


logger = logging.getLogger("audible_cli.cmds.cmd_download")

CLIENT_HEADERS = {"User-Agent": "Audible/671 CFNetwork/1240.0.4 Darwin/20.6.0"}

QUEUE = None


class DownloadCounter:
    def __init__(self):
        self._aax: int = 0
        self._aaxc: int = 0
        self._annotation: int = 0
        self._chapter: int = 0
        self._cover: int = 0
        self._pdf: int = 0
        self._voucher: int = 0
        self._voucher_saved: int = 0
        self._aycl = 0
        self._aycl_voucher = 0
        self._spatial = 0

    @property
    def spatial(self):
        return self._spatial

    def count_spatial(self):
        self._spatial += 1
        logger.debug("Currently downloaded spatial files: %s", self.spatial)

    @property
    def aax(self):
        return self._aax

    def count_aax(self):
        self._aax += 1
        logger.debug("Currently downloaded aax files: %s", self.aax)

    @property
    def aaxc(self):
        return self._aaxc

    def count_aaxc(self):
        self._aaxc += 1
        logger.debug("Currently downloaded aaxc files: %s", self.aaxc)

    @property
    def aycl(self):
        return self._aycl

    def count_aycl(self):
        self._aycl += 1
        # log as error to display this message in any cases
        logger.debug("Currently downloaded aycl files: %s", self.aycl)

    @property
    def aycl_voucher(self):
        return self._aycl_voucher

    def count_aycl_voucher(self):
        self._aycl_voucher += 1
        # log as error to display this message in any cases
        logger.debug("Currently downloaded aycl voucher files: %s", self.aycl_voucher)

    @property
    def annotation(self):
        return self._annotation

    def count_annotation(self):
        self._annotation += 1
        logger.debug("Currently downloaded annotations: %s", self.annotation)

    @property
    def chapter(self):
        return self._chapter

    def count_chapter(self):
        self._chapter += 1
        logger.debug("Currently downloaded chapters: %s", self.chapter)

    @property
    def cover(self):
        return self._cover

    def count_cover(self):
        self._cover += 1
        logger.debug("Currently downloaded covers: %s", self.cover)

    @property
    def pdf(self):
        return self._pdf

    def count_pdf(self):
        self._pdf += 1
        logger.debug("Currently downloaded PDFs: %s", self.pdf)

    @property
    def voucher(self):
        return self._voucher

    def count_voucher(self):
        self._voucher += 1
        logger.debug("Currently downloaded voucher files: %s", self.voucher)

    @property
    def voucher_saved(self):
        return self._voucher_saved

    def count_voucher_saved(self):
        self._voucher_saved += 1
        logger.debug("Currently saved voucher files: %s", self.voucher_saved)

    def as_dict(self) -> dict:
        return {
            "aax": self.aax,
            "aaxc": self.aaxc,
            "annotation": self.annotation,
            "chapter": self.chapter,
            "cover": self.cover,
            "pdf": self.pdf,
            "voucher": self.voucher,
            "voucher_saved": self.voucher_saved,
            "aycl": self.aycl,
            "aycl_voucher": self.aycl_voucher,
            "spatial": self.spatial,
        }

    def has_downloads(self):
        for _, v in self.as_dict().items():
            if v > 0:
                return True

        return False


counter = DownloadCounter()


def enqueue(cmd, kwargs) -> None:
    """Put one job on the queue and let the running total know.

    A book that has to be fetched in parts discovers its jobs while the
    queue is already draining, so the total taken at the start would be
    short by exactly those.
    """
    QUEUE.put_nowait((cmd, kwargs))
    grow_summary_total()


async def download_cover(
    client, output_dir, base_filename, item, res, overwrite_existing
):
    filename = f"{base_filename}_({res!s}).jpg"
    filepath = output_dir / filename

    url = item.get_cover_url(res)
    if url is None:
        # A step above the other "nothing to fetch" cases here: this size
        # was asked for.
        logger.warning("No COVER with size %s found for %s", res, item.full_title)
        return

    dl = Downloader(url, filepath, client, overwrite_existing, "image/jpeg")
    downloaded = await dl.run(stream=False, pb=False)

    if downloaded:
        counter.count_cover()


async def download_pdf(client, output_dir, base_filename, item, overwrite_existing):
    url = item.get_pdf_url()
    if url is None:
        logger.info("No PDF found for %s", item.full_title)
        return

    filename = base_filename + ".pdf"
    filepath = output_dir / filename
    dl = Downloader(
        url,
        filepath,
        client,
        overwrite_existing,
        ["application/octet-stream", "application/pdf"],
    )
    downloaded = await dl.run(stream=False, pb=False)

    if downloaded:
        counter.count_pdf()


async def download_chapters(
    output_dir, base_filename, item, quality, overwrite_existing, chapter_type
):
    if not output_dir.is_dir():
        raise DirectoryDoesNotExists(output_dir)

    filename = base_filename + "-chapters.json"
    file = output_dir / filename
    if file.exists() and not overwrite_existing:
        logger.info("File %s already exists. Skip saving chapters", file)
        return True

    try:
        metadata = await item.get_content_metadata(quality, chapter_type=chapter_type)
    except NotFoundError:
        logger.info("No chapters found for %s.", item.full_title)
        return
    metadata = json.dumps(metadata, indent=4)
    async with aiofiles.open(file, "w") as f:
        await f.write(metadata)
    logger.info("Chapter file saved in style '%s' to %s.", chapter_type.upper(), file)
    counter.count_chapter()


async def download_annotations(output_dir, base_filename, item, overwrite_existing):
    if not output_dir.is_dir():
        raise DirectoryDoesNotExists(output_dir)

    filename = base_filename + "-annotations.json"
    file = output_dir / filename
    if file.exists() and not overwrite_existing:
        logger.info("File %s already exists. Skip saving annotations", file)
        return True

    try:
        annotation = await item.get_annotations()
    except NotFoundError:
        logger.info("No annotations found for %s.", item.full_title)
        return
    annotation = json.dumps(annotation, indent=4)
    async with aiofiles.open(file, "w") as f:
        await f.write(annotation)
    logger.info("Annotation file saved to %s.", file)
    counter.count_annotation()


async def _get_audioparts(item):
    parts = []
    child_library: Library = await item.get_child_items()
    if child_library is not None:
        for child in child_library:
            if (
                child.content_delivery_type is not None
                and child.content_delivery_type == "AudioPart"
            ):
                parts.append(child)

    return parts


async def _add_audioparts_to_queue(
    client,
    output_dir,
    filename_mode,
    filename_length,
    item,
    quality,
    overwrite_existing,
    aax_fallback,
    download_mode,
):
    parts = await _get_audioparts(item)

    if download_mode == "aax":
        get_aax = True
        get_aaxc = False
    else:
        get_aax = False
        get_aaxc = True

    for part in parts:
        queue_job(
            get_cover=None,
            get_pdf=None,
            get_annotation=None,
            get_chapters=None,
            chapter_type=None,
            get_aax=get_aax,
            get_aaxc=get_aaxc,
            client=client,
            output_dir=output_dir,
            filename_mode=filename_mode,
            filename_length=filename_length,
            item=part,
            cover_sizes=None,
            quality=quality,
            overwrite_existing=overwrite_existing,
            aax_fallback=aax_fallback,
        )


async def download_aax(
    client,
    output_dir,
    base_filename,
    item,
    quality,
    overwrite_existing,
    aax_fallback,
    filename_mode,
    filename_length,
):
    # url, codec = await item.get_aax_url(quality)
    try:
        url, codec = await item.get_aax_url_old(quality)
    except NotDownloadableAsAAX:
        if aax_fallback:
            logger.info("Fallback to aaxc for %s", item.full_title)
            return await download_aaxc(
                client=client,
                output_dir=output_dir,
                base_filename=base_filename,
                item=item,
                quality=quality,
                overwrite_existing=overwrite_existing,
                filename_mode=filename_mode,
                filename_length=filename_length,
            )
        raise

    filename = base_filename + f"-{codec}.aax"
    filepath = output_dir / filename

    dl = NewDownloader(
        source=url, client=client, expected_types=list(AAX_CONTENT_TYPES)
    )
    downloaded = await dl.run(target=filepath, force_reload=overwrite_existing)

    if downloaded.status == Status.Success:
        counter.count_aax()
    elif downloaded.status == Status.DownloadIndividualParts:
        logger.info(
            "Item %s must be downloaded in parts. Adding parts to queue", filepath
        )
        await _add_audioparts_to_queue(
            client=client,
            output_dir=output_dir,
            filename_mode=filename_mode,
            filename_length=filename_length,
            item=item,
            quality=quality,
            overwrite_existing=overwrite_existing,
            download_mode="aax",
            aax_fallback=aax_fallback,
        )


async def _reuse_voucher(lr_file, item):
    logger.info("Loading data from voucher file %s.", lr_file)
    async with aiofiles.open(lr_file) as f:
        lr = await f.read()
    lr = json.loads(lr)
    content_license = lr["content_license"]

    status_code = content_license["status_code"]
    if status_code != "Granted":
        raise LicenseDenied(f"License in {lr_file} is not granted: {status_code}")

    # try to get the user id
    user_id = None
    if item._client is not None:
        auth = item._client.auth
        if auth.customer_info is not None:
            user_id = auth.customer_info.get("user_id")

    # Verification of allowed user
    if user_id is None:
        logger.debug("No user id found. Skip user verification.")
    elif "allowed_users" in content_license:
        allowed_users = content_license["allowed_users"]
        if allowed_users and user_id not in allowed_users:
            # Don't proceed here to prevent overwriting voucher file
            msg = f"The current user is not entitled to use the voucher {lr_file}."
            raise AudibleCliException(msg)
    else:
        logger.debug("%s does not contain allowed users key.", lr_file)

    # Verification of voucher validity
    # Test the value, not just the key: the field can be present but null
    if content_license.get("refresh_date"):
        refresh_date = content_license["refresh_date"]
        refresh_date = datetime_type.convert(refresh_date, None, None)
        if refresh_date < datetime.now(UTC):
            raise VoucherNeedRefresh(lr_file)

    content_metadata = content_license["content_metadata"]
    url = httpx.URL(content_metadata["content_url"]["offline_url"])
    codec = content_metadata["content_reference"]["content_format"]

    expires = url.params.get("Expires")
    if expires:
        expires = datetime.fromtimestamp(int(expires), tz=UTC)
        now = datetime.now(UTC)
        if expires < now:
            raise DownloadUrlExpired(lr_file)

    return lr, url, codec


def _finished_downloads(output_dir, base_filename, item, quality):
    """What an earlier attempt at this title may have left behind.

    Worth guessing because it saves a license request, and a license costs
    a voucher whether or not anything is found. `_get_codec` knows the AAXC
    name up front, but a podcast episode has no codec until its license
    arrives, so every run used to buy one for an episode already on disk.
    A voucher counts as a find: a download that died after writing it can
    reuse that license.
    """
    folder = pathlib.Path(output_dir)
    codec, _ = item._get_codec(quality)
    if codec is not None:
        yield folder / f"{base_filename}-{codec}.aaxc"
        return

    # The name is `<title>-<format>` and a format carries no hyphen, so the
    # last one separates them. A wildcard cannot say "exactly one segment"
    # and would let `Foo` claim `Foo-Bar-MPEG.mp3`, so both halves are
    # compared, the format in whatever casing Audible used. The title is
    # escaped because brackets in it would read as a character class.
    seen = set()
    escaped = glob.escape(base_filename)
    for found in sorted(folder.glob(f"{escaped}-*.mp3")) + sorted(
        folder.glob(f"{escaped}-*.voucher")
    ):
        title, _, content_format = found.stem.rpartition("-")
        if title != base_filename or content_format.lower() != "mpeg":
            continue
        candidate = found.with_suffix(".mp3")
        if candidate not in seen:
            seen.add(candidate)
            yield candidate


async def download_aaxc(
    client,
    output_dir,
    base_filename,
    item,
    quality,
    overwrite_existing,
    filename_mode,
    filename_length,
):
    lr, url, codec = None, None, None

    # https://github.com/mkb79/audible-cli/issues/60
    if not overwrite_existing:
        for filepath in _finished_downloads(output_dir, base_filename, item, quality):
            lr_file = filepath.with_suffix(".voucher")

            if lr_file.is_file():
                if filepath.is_file():
                    logger.info("File %s already exists. Skip download.", lr_file)
                    logger.info("File %s already exists. Skip download.", filepath)
                    return

                try:
                    lr, url, codec = await _reuse_voucher(lr_file, item)
                except DownloadUrlExpired:
                    logger.debug(
                        "Download url in %s is expired. Refreshing license.", lr_file
                    )
                    overwrite_existing = True
                except VoucherNeedRefresh:
                    logger.debug(
                        "Refresh date for voucher %s reached. Refreshing license.",
                        lr_file,
                    )
                    overwrite_existing = True
                break

    is_aycl = item.benefit_id == "AYCL"

    if lr is None or url is None or codec is None:
        url, codec, lr = await item.get_aaxc_url(quality)
        counter.count_voucher()
        if is_aycl:
            counter.count_aycl_voucher()

    if codec.lower() == "mpeg":
        ext = "mp3"
    else:
        ext = "aaxc"

    filepath = pathlib.Path(output_dir) / f"{base_filename}-{codec}.{ext}"
    lr_file = filepath.with_suffix(".voucher")

    if lr_file.is_file() and not overwrite_existing:
        logger.info("File %s already exists. Skip download.", lr_file)
    else:
        lr = json.dumps(lr, indent=4)
        async with aiofiles.open(lr_file, "w") as f:
            await f.write(lr)
        logger.info("Voucher file saved to %s.", lr_file)
        counter.count_voucher_saved()

    dl = NewDownloader(
        source=url,
        client=client,
        expected_types=list(AAXC_CONTENT_TYPES),
    )
    downloaded = await dl.run(target=filepath, force_reload=overwrite_existing)

    if downloaded.status == Status.Success:
        counter.count_aaxc()
        if is_aycl:
            counter.count_aycl()
    elif downloaded.status == Status.DownloadIndividualParts:
        logger.info(
            "Item %s must be downloaded in parts. Adding parts to queue", filepath
        )
        await _add_audioparts_to_queue(
            client=client,
            output_dir=output_dir,
            filename_mode=filename_mode,
            filename_length=filename_length,
            item=item,
            quality=quality,
            overwrite_existing=overwrite_existing,
            aax_fallback=False,
            download_mode="aaxc",
        )


class NotSpatial(AudibleCliException):
    """The title has no spatial audio rendition, so there is nothing to fetch."""


class SpatialDownloader:
    """The one Android phone that decrypts every ``--spatial`` title of a run.

    The phone holds the Widevine L1 key; the host never sees it. The helper
    is started on first use and shared, and the phone decrypts one title at
    a time.
    """

    def __init__(self, serial: str | None = None) -> None:
        self.serial = serial
        self._device: L1Device | None = None
        self._lock = threading.Lock()

    def device(self) -> L1Device:
        """The started helper (blocking; call it from a worker thread)."""
        with self._lock:
            return self._device_locked()

    def _device_locked(self) -> L1Device:
        """`device()` for a caller that already holds the lock."""
        if self._device is None:
            device = L1Device(self.serial)
            health = device.start()
            level = health.get("securityLevel")
            logger.info(
                "Decrypting on %s: Widevine %s (CDM %s)",
                device.serial,
                level,
                health.get("version"),
            )
            if level != "L1":
                device.close()
                raise L1DeviceError(f"{device.serial} does not report Widevine L1")
            self._device = device
        return self._device

    def decrypt(
        self,
        asin: str,
        encrypted: pathlib.Path,
        plain: pathlib.Path,
        mp4,
        on_event=None,
    ) -> dict:
        """Push the encrypted stream, decrypt it on the phone and pull it back.

        Blocking, and serialized: the helper serves one title at a time.
        """
        with self._lock:
            device = self._device_locked()
            remote_in = f"{REMOTE_DIR}/{asin}.mp4"
            remote_out = f"{REMOTE_DIR}/{asin}.ec3"
            try:
                logger.info(
                    "Pushing the encrypted stream of %s to %s.", asin, device.serial
                )
                device.push(encrypted, remote_in)
                result = device.call(
                    "decrypt",
                    path=remote_in,
                    output=remote_out,
                    keyId=mp4.key_id,
                    iv0=f"{mp4.samples[0].iv:032x}",
                    frameSize=mp4.frame_size,
                    chunkFrames=10,
                    frameCount=len(mp4.samples),
                    startFrame=0,
                    runs=mp4.runs(),
                    on_event=on_event,
                )
                device.pull(remote_out, plain)
            finally:
                device.shell(f"rm -f {REMOTE_DIR}/*.mp4 {REMOTE_DIR}/*.ec3")
        if result["syncBad"] or result["errors"]:
            raise L1DeviceError(
                f"{device.serial} reported {result['syncBad']} bad frames and "
                f"{result['errors']} errors for {asin}"
            )
        return result

    def close(self) -> None:
        with self._lock:
            if self._device is not None:
                self._device.close()
                self._device = None


async def download_spatial(
    api_client,
    output_dir,
    base_filename,
    item,
    overwrite_existing,
    spatial: SpatialDownloader,
):
    """Archive a spatial title (Dolby Atmos, E-AC-3 JOC) as an unencrypted MP4.

    Audible serves spatial titles as Widevine-licensed DASH. The license is
    obtained on the phone, the stream is decrypted there undecoded, and the
    plaintext is rebuilt into the original container structure.
    """
    asin = item.asin
    target = pathlib.Path(output_dir) / f"{base_filename}.mp4"
    sidecar = target.with_suffix(".spatial.json")
    if target.is_file() and not overwrite_existing:
        logger.info("File %s already exists. Skip download.", target)
        return

    logger.info("Requesting the spatial license for %s (%s).", item.full_title, asin)
    try:
        content_license = await request_spatial_license(api_client, asin)
    except RuntimeError as e:
        raise NotSpatial(f"{asin} has no spatial audio rendition ({e})") from e
    manifest = fetch_manifest(content_license["license_response"])
    chapters = (content_license.get("content_metadata") or {}).get("chapter_info") or {}
    logger.info(
        "%s: spatial audio, codec %s, %.1f min",
        item.full_title,
        manifest.codec,
        manifest.duration_s / 60,
    )

    with tempfile.TemporaryDirectory(prefix="audible-spatial-") as tmp_name:
        tmp = pathlib.Path(tmp_name)
        encrypted, plain_file = tmp / "encrypted.mp4", tmp / "plain.ec3"

        bar = take_progressbar(
            target, await asyncio.to_thread(media_size, manifest.media_url)
        )
        shown = 0

        def downloaded(done: int, total: int) -> None:
            nonlocal shown
            if bar is not None:
                bar.update(done - shown)
            shown = done

        await asyncio.to_thread(
            download_media, manifest.media_url, encrypted, downloaded
        )
        if bar is not None:
            bar.close()
        data = encrypted.read_bytes()
        mp4 = parse_cenc_mp4(data)
        if not mp4.continuous_counter():
            raise AudibleCliException(
                f"{asin}: sample IVs are not a continuous AES-CTR counter"
            )
        frames, frame_size = len(mp4.samples), mp4.frame_size
        logger.info(
            "%s: %.1f MB, %d frames of %d bytes",
            asin,
            len(data) / 1e6,
            frames,
            frame_size,
        )

        challenge = await asyncio.to_thread(
            spatial.device().call, "challenge", pssh=manifest.pssh
        )
        license_response = await api_client.post(
            f"content/{asin}/drmlicense",
            body={
                "consumption_type": "Download",
                "drm_type": "Widevine",
                "tenant_id": "Audible",
                "licenseChallenge": challenge["challenge"],
            },
        )
        key_status = (
            await asyncio.to_thread(
                spatial.device().call, "response", response=license_response["license"]
            )
        )["keyStatus"]
        if key_status.get("PlayAllowed") != "True":
            raise AudibleCliException(
                f"{asin}: the license is not playable: {key_status}"
            )

        bar = take_progressbar(target, frames)
        shown = 0

        def decrypted(event: dict) -> None:
            nonlocal shown
            if bar is not None:
                bar.update(event["frames"] - shown)
            shown = event["frames"]

        result = await asyncio.to_thread(
            spatial.decrypt, asin, encrypted, plain_file, mp4, decrypted
        )
        if bar is not None:
            bar.update(frames - shown)
            bar.close()
        logger.info(
            "%s: decrypted on the phone in %.0f s", asin, result["elapsedMs"] / 1000
        )

        plain = plain_file.read_bytes()
        if len(plain) != frames * frame_size:
            raise AudibleCliException(
                f"{asin}: the decrypted stream is {len(plain)} bytes, "
                f"expected {frames * frame_size}"
            )
        bad = sum(
            1
            for i in range(0, len(plain), frame_size)
            if plain[i : i + 2] != b"\x0b\x77"
        )
        if bad:
            raise AudibleCliException(
                f"{asin}: {bad} of {frames} frames lack the E-AC-3 syncword"
            )
        target.write_bytes(
            await asyncio.to_thread(remux_clear, data, plain, frame_size)
        )
        sidecar.write_text(
            json.dumps(
                {
                    "asin": asin,
                    "title": item.full_title,
                    "codec": manifest.codec,
                    "duration_s": manifest.duration_s,
                    "frame_size": frame_size,
                    "frames": frames,
                    "kid": mp4.key_id,
                    # A checksum of the stream, not a security function.
                    "md5_ec3": hashlib.md5(plain, usedforsecurity=False).hexdigest(),
                    "output": target.name,
                    "chapters": chapters,
                },
                indent=2,
            )
        )
    counter.count_spatial()
    logger.info("File %s saved.", target)


class DownloadRun:
    """Tracks failures across all consumers of a single download run."""

    def __init__(self, ignore_errors: bool):
        self.ignore_errors = ignore_errors
        # Set as soon as a job fails while --ignore-errors is not in effect
        self.abort = asyncio.Event()
        self.errors: list[Exception] = []
        # Jobs dropped without running because the run was aborted
        self.skipped = 0

    def record(self, error: Exception) -> None:
        self.errors.append(error)
        if not self.ignore_errors:
            # Let running downloads finish, but start no new ones
            self.abort.set()

    def raise_for_errors(self) -> None:
        if not self.errors:
            return

        msg = f"{len(self.errors)} job(s) failed"
        if self.skipped:
            msg += f", {self.skipped} skipped after the abort"
        if not self.ignore_errors:
            msg += ". Use --ignore-errors to download the rest anyway"

        raise AudibleCliException(msg)


async def consume(run: DownloadRun):
    while True:
        cmd, kwargs = await QUEUE.get()
        try:
            # Never leave this loop on error. A consumer that dies stops
            # taking items, and once every consumer is gone QUEUE.join()
            # waits forever for jobs nobody will pick up.
            if run.abort.is_set():
                run.skipped += 1
                continue

            await cmd(**kwargs)
        except NotSpatial as e:
            # Nothing to fetch for this title; the rest of the selection
            # is unaffected.
            logger.warning("%s", e)
        except Exception as e:
            # The bare exception names neither the title nor the kind of
            # file, which leaves nothing to act on.
            item = kwargs.get("item")
            logger.error(
                "%s failed for %s (%s): %s: %s",
                cmd.__name__,
                getattr(item, "full_title", "unknown title"),
                getattr(item, "asin", "unknown asin"),
                type(e).__name__,
                e,
            )
            run.record(e)
        finally:
            # Counted whether it ran, failed or was skipped after an abort:
            # the summary tracks how much of the queue is behind us, not how
            # much of it succeeded.
            advance_summary()
            QUEUE.task_done()


async def drain_queue(run: DownloadRun, sim_jobs: int):
    """Work off QUEUE with `sim_jobs` consumers until it is empty."""
    consumers = [asyncio.create_task(consume(run)) for _ in range(sim_jobs)]
    joiner = asyncio.create_task(QUEUE.join())
    try:
        # A consumer only ever finishes by dying. Waiting on them next to the
        # join means such a death surfaces here, instead of leaving
        # QUEUE.join() waiting for items that nobody will pick up anymore.
        await asyncio.wait([joiner, *consumers], return_when=asyncio.FIRST_COMPLETED)
        if not joiner.done():
            # A consumer ended while jobs were still queued. Surface why, so
            # the run does not look like it merely finished early.
            for consumer in consumers:
                if consumer.done() and not consumer.cancelled():
                    exc = consumer.exception()
                    if exc is not None:
                        raise exc

            raise AudibleCliException(
                "A download worker stopped unexpectedly, the remaining jobs "
                "were not processed"
            )
    finally:
        # the consumer is still awaiting an item, cancel it
        joiner.cancel()
        for consumer in consumers:
            consumer.cancel()

        await asyncio.gather(joiner, *consumers, return_exceptions=True)
        display_counter()


def queue_job(
    get_cover,
    get_pdf,
    get_annotation,
    get_chapters,
    get_aax,
    get_aaxc,
    client,
    output_dir,
    filename_mode,
    filename_length,
    item,
    cover_sizes,
    chapter_type,
    quality,
    overwrite_existing,
    aax_fallback,
    get_spatial=False,
    api_client=None,
    spatial=None,
):
    base_filename = item.create_base_filename(filename_mode, filename_length)

    if get_cover:
        for cover_size in cover_sizes:
            cmd = download_cover
            kwargs = {
                "client": client,
                "output_dir": output_dir,
                "base_filename": base_filename,
                "item": item,
                "res": cover_size,
                "overwrite_existing": overwrite_existing,
            }
            enqueue(cmd, kwargs)

    if get_pdf:
        cmd = download_pdf
        kwargs = {
            "client": client,
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "overwrite_existing": overwrite_existing,
        }
        enqueue(cmd, kwargs)

    if get_chapters:
        cmd = download_chapters
        kwargs = {
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "quality": quality,
            "overwrite_existing": overwrite_existing,
            "chapter_type": chapter_type,
        }
        enqueue(cmd, kwargs)

    if get_annotation:
        cmd = download_annotations
        kwargs = {
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "overwrite_existing": overwrite_existing,
        }
        enqueue(cmd, kwargs)

    if get_aax:
        cmd = download_aax
        kwargs = {
            "client": client,
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "quality": quality,
            "overwrite_existing": overwrite_existing,
            "aax_fallback": aax_fallback,
            "filename_mode": filename_mode,
            "filename_length": filename_length,
        }
        enqueue(cmd, kwargs)

    if get_spatial:
        cmd = download_spatial
        kwargs = {
            "api_client": api_client,
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "overwrite_existing": overwrite_existing,
            "spatial": spatial,
        }
        enqueue(cmd, kwargs)

    if get_aaxc:
        cmd = download_aaxc
        kwargs = {
            "client": client,
            "output_dir": output_dir,
            "base_filename": base_filename,
            "item": item,
            "quality": quality,
            "overwrite_existing": overwrite_existing,
            "filename_mode": filename_mode,
            "filename_length": filename_length,
        }
        enqueue(cmd, kwargs)


def display_counter():
    if counter.has_downloads():
        logger.info("The download ended with the following result:")
        for k, v in counter.as_dict().items():
            if v == 0:
                continue

            if k == "voucher_saved":
                k = "voucher"
            elif k == "aycl_voucher":
                k = "aycl voucher"
            elif k == "voucher":
                diff = v - counter.voucher_saved
                if diff > 0:
                    logger.info("Unsaved voucher: %s", diff)
                continue
            logger.info("New %s files: %s", k, v)
    else:
        logger.info("No new files downloaded.")


@click.command("download")
@click.option(
    "--output-dir",
    "-o",
    type=click.Path(exists=True, dir_okay=True),
    default=pathlib.Path().cwd(),
    help="output dir, uses current working dir as default",
)
@click.option(
    "--all",
    is_flag=True,
    help="download all library items, overrides --asin and --title options",
)
@click.option("--asin", "-a", multiple=True, help="asin of the audiobook")
@click.option(
    "--title", "-t", multiple=True, help="title of the audiobook (partial search)"
)
@click.option("--aax", is_flag=True, help="Download book in aax format")
@click.option(
    "--aaxc", is_flag=True, help="Download book in aaxc format incl. voucher file"
)
@click.option(
    "--aax-fallback",
    is_flag=True,
    help="Download book in aax format and fallback to aaxc, if former is not supported.",
)
@click.option(
    "--spatial",
    is_flag=True,
    help=(
        "Download spatial audio titles (Dolby Atmos) as unencrypted MP4, decrypted "
        "on a Widevine L1 Android phone connected over adb."
    ),
)
@click.option(
    "--device",
    "-d",
    default=None,
    help=(
        "adb serial of the phone that decrypts --spatial titles "
        "(default: the only connected device)."
    ),
)
@click.option(
    "--quality",
    "-q",
    default="best",
    show_default=True,
    type=click.Choice(QUALITIES),
    help="download quality",
)
@click.option(
    "--pdf", is_flag=True, help="downloads the pdf in addition to the audiobook"
)
@click.option(
    "--cover", is_flag=True, help="downloads the cover in addition to the audiobook"
)
@click.option(
    "--cover-size",
    type=click.Choice(
        ["252", "315", "360", "408", "500", "558", "570", "882", "900", "1215"]
    ),
    default=["500"],
    multiple=True,
    help="The cover pixel size. This option can be provided multiple times.",
)
@click.option("--chapter", is_flag=True, help="Saves chapter metadata as JSON file.")
@click.option(
    "--chapter-type",
    default="config",
    type=click.Choice(
        [*API_CHAPTER_TYPES, CLI_CHAPTER_TYPE_CONFIG], case_sensitive=False
    ),
    help="The chapter type.",
)
@click.option(
    "--annotation",
    is_flag=True,
    help="saves the annotations (e.g. bookmarks, notes) as JSON file",
)
@start_date_option
@end_date_option
@click.option("--no-confirm", "-y", is_flag=True, help="start without confirm")
@click.option("--overwrite", is_flag=True, help="rename existing files")
@click.option(
    "--ignore-errors", is_flag=True, help="ignore errors and continue with the rest"
)
@click.option(
    "--jobs",
    "-j",
    type=click.IntRange(min=1),
    default=3,
    show_default=True,
    help="number of simultaneous downloads",
)
@click.option("--no-progress", is_flag=True, help="do not show progress bars")
@click.option(
    "--filename-mode",
    "-f",
    type=click.Choice(
        ["config", "ascii", "asin_ascii", "unicode", "asin_unicode", "asin_only"]
    ),
    default="config",
    help="Filename mode to use. [default: config]",
)
@click.option(
    "--filename-length",
    "-l",
    default=230,
    show_default=True,
    help="Maximum filename length.",
)
@timeout_option
@click.option(
    "--resolve-podcasts",
    is_flag=True,
    help="Resolve podcasts to download a single episode via asin or title",
)
@click.option(
    "--ignore-podcasts", is_flag=True, help="Ignore a podcast if it has episodes"
)
@bunch_size_option
@pass_session
@pass_client(headers=CLIENT_HEADERS)
async def cli(session, api_client, **params):
    """Download audiobook(s) from library."""
    client = api_client.session
    output_dir = pathlib.Path(params.get("output_dir")).resolve()

    # which item(s) to download
    get_all = params.get("all") is True
    asins = params.get("asin")
    titles = params.get("title")
    if get_all and (asins or titles):
        raise click.BadOptionUsage(
            "--all", "`--all` can not be used together with `--asin` or `--title`"
        )

    # what to download
    get_aax = params.get("aax")
    get_aaxc = params.get("aaxc")
    aax_fallback = params.get("aax_fallback")
    if aax_fallback:
        if get_aax:
            logger.info(
                "Using --aax is redundant and can be left when using --aax-fallback"
            )
        get_aax = True
        if get_aaxc:
            logger.warning(
                "--aaxc is redundant with --aax-fallback (fallback already uses aaxc)."
            )
    get_spatial = params.get("spatial")
    get_annotation = params.get("annotation")
    get_chapters = params.get("chapter")
    get_cover = params.get("cover")
    get_pdf = params.get("pdf")
    if not any(
        [
            get_aax,
            get_aaxc,
            get_spatial,
            get_annotation,
            get_chapters,
            get_cover,
            get_pdf,
        ]
    ):
        raise click.BadOptionUsage(
            "",
            "No download format specified. You must select at least one of:\n\n"
            "  Audio formats:\n"
            "    --aax          Download as AAX format\n"
            "    --aaxc         Download as AAXC format (recommended)\n"
            "    --aax-fallback Download as AAX with fallback to AAXC\n"
            "    --spatial      Download spatial audio (Dolby Atmos), decrypted "
            "on a Widevine L1 Android phone\n\n"
            "  Additional content:\n"
            "    --pdf          Download PDF (if available)\n"
            "    --cover        Download cover image\n"
            "    --chapter      Download chapter metadata\n"
            "    --annotation   Download annotations/bookmarks\n\n"
            "Example: audible download --aaxc -a <ASIN>",
        )

    # additional options
    sim_jobs = params.get("jobs")
    show_progress = not params.get("no_progress")
    quality = params.get("quality")
    cover_sizes = list(set(params.get("cover_size")))
    overwrite_existing = params.get("overwrite")
    ignore_errors = params.get("ignore_errors")
    no_confirm = params.get("no_confirm")
    resolve_podcasts = params.get("resolve_podcasts")
    ignore_podcasts = params.get("ignore_podcasts")
    if all([resolve_podcasts, ignore_podcasts]):
        raise click.BadOptionUsage(
            "",
            "Cannot use --ignore-podcasts with --resolve-podcasts. "
            "Choose one: either resolve podcasts to individual episodes, "
            "or ignore them entirely.",
        )
    bunch_size = session.params.get("bunch_size")

    start_date = session.params.get("start_date")
    end_date = session.params.get("end_date")
    if all([start_date, end_date]) and start_date > end_date:
        raise click.BadOptionUsage(
            "", "Start date must be before or equal to the end date."
        )

    if start_date is not None:
        logger.info(
            "Selected start date: %s", start_date.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        )
    if end_date is not None:
        logger.info("Selected end date: %s", end_date.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))

    # Started on first use, so that a run without a spatial job needs no phone
    spatial = SpatialDownloader(params.get("device"))

    chapter_type = params.get("chapter_type")
    if chapter_type == CLI_CHAPTER_TYPE_CONFIG:
        chapter_type = (
            session.config.get_profile_option(session.selected_profile, "chapter_type")
            or "Tree"
        )

    filename_mode = params.get("filename_mode")
    if filename_mode == "config":
        filename_mode = (
            session.config.get_profile_option(session.selected_profile, "filename_mode")
            or "ascii"
        )

    filename_length = params.get("filename_length")

    # fetch the user library
    library = await Library.from_api_full_sync(
        api_client,
        image_sizes=", ".join(cover_sizes),
        bunch_size=bunch_size,
        response_groups=(
            "product_desc, media, product_attrs, relationships, "
            "series, customer_rights, pdf_url"
        ),
        start_date=start_date,
        end_date=end_date,
        status="Active",
    )

    if resolve_podcasts:
        # The parents go: they are what the episodes came from, and a
        # parent has no audio of its own to download.
        await library.resolve_podcasts(
            start_date=start_date, end_date=end_date, remove_parents=True
        )

    # collect jobs
    jobs = []

    if get_all:
        asins = []
        titles = []
        for i in library:
            # The library metadata says which titles are spatial; asking
            # Audible for a spatial license of the others would only be
            # answered with a denial.
            if get_spatial and not i.has_spatial_audio():
                continue
            jobs.append(i.asin)
        if get_spatial:
            logger.info(
                "%d of %d library titles are spatial audio.",
                len(jobs),
                len(library),
            )

    for asin in asins:
        if library.has_asin(asin):
            jobs.append(asin)
        else:
            if not ignore_errors:
                logger.error("Asin %s not found in library.", asin)
                raise click.Abort()
            logger.error("Skip asin %s: Not found in library", asin)

    for title in titles:
        match = library.search_item_by_title(title)
        full_match = [i for i in match if i[1] == 100]

        if match:
            if no_confirm:
                [jobs.append(i[0].asin) for i in full_match or match]
            else:
                choices = []
                for i in full_match or match:
                    a = i[0].asin
                    t = i[0].full_title
                    c = questionary.Choice(title=f"{a} # {t}", value=a)
                    choices.append(c)

                answer = await questionary.checkbox(
                    f"Found the following matches for '{title}'. Which you want to download?",
                    choices=choices,
                    output=selection_output(),
                ).unsafe_ask_async()
                if answer is not None:
                    [jobs.append(i) for i in answer]

        else:
            logger.error("Skip title %s: Not found in library", title)

    # set queue
    global QUEUE
    QUEUE = asyncio.Queue()

    for job in jobs:
        item = library.get_item_by_asin(job)
        items = [item]
        odir = pathlib.Path(output_dir)

        if item.is_parent_podcast():
            if ignore_podcasts:
                continue

            items.remove(item)
            if item._children is None:
                await item.get_child_items(start_date=start_date, end_date=end_date)

            for i in item._children:
                if i.asin not in jobs:
                    items.append(i)

            podcast_dir = item.create_base_filename(filename_mode)
            odir = output_dir / podcast_dir
            if not odir.is_dir():
                odir.mkdir(parents=True)

        for item in items:
            queue_job(
                get_cover=get_cover,
                get_pdf=get_pdf,
                get_annotation=get_annotation,
                get_chapters=get_chapters,
                get_aax=get_aax,
                get_aaxc=get_aaxc,
                get_spatial=get_spatial,
                client=client,
                api_client=api_client,
                spatial=spatial,
                output_dir=odir,
                filename_mode=filename_mode,
                filename_length=filename_length,
                item=item,
                cover_sizes=cover_sizes,
                chapter_type=chapter_type,
                quality=quality,
                overwrite_existing=overwrite_existing,
                aax_fallback=aax_fallback,
            )

    # schedule the consumer
    run = DownloadRun(ignore_errors)
    # One reserved row per consumer, which is the most bars that can be
    # alive at once, plus one for the running total.
    try:
        with docked_progress(sim_jobs, enabled=show_progress, total=QUEUE.qsize()):
            await drain_queue(run, sim_jobs)
    finally:
        spatial.close()
    run.raise_for_errors()
