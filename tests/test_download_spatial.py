"""`audible download --spatial` archives spatial audio through an L1 phone.

The phone, Audible and the media server are replaced by fakes; what is under
test is the wiring inside the download command.
"""

import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from audible_cli.cmds import cmd_download
from audible_cli.config import Session
from audible_cli.exceptions import AudibleCliException
from audible_cli.models import Library


FRAME = b"\x0b\x77" + b"\0" * 3070


class FakeApiClient:
    """Answers the two API calls a spatial download makes."""

    def __init__(self, licenses):
        self.licenses = licenses
        self.session = nullcontext()
        self.requests = []

    async def post(self, path, body):
        self.requests.append((path, body))
        return {"license": "widevine-license"}


class FakeDevice:
    def __init__(self):
        self.calls = []

    def call(self, cmd, on_event=None, **kwargs):
        self.calls.append((cmd, kwargs))
        if cmd == "challenge":
            return {"challenge": "challenge"}
        if cmd == "response":
            return {"keyStatus": {"PlayAllowed": "True"}}
        raise AssertionError(f"unexpected helper command {cmd}")


class FakePhone:
    """Stands in for SpatialDownloader: one shared, finally closed helper."""

    def __init__(self):
        self.helper = FakeDevice()
        self.closed = False
        self.decrypted = []

    def device(self):
        return self.helper

    def decrypt(self, asin, encrypted, plain, mp4, on_event=None):
        self.decrypted.append((asin, encrypted.stat().st_size, mp4.key_id))
        plain.write_bytes(FRAME * len(mp4.samples))
        if on_event is not None:
            on_event({"frames": len(mp4.samples)})
        return {"elapsedMs": 1200, "syncBad": 0, "errors": 0}

    def close(self):
        self.closed = True


def spatial_library(*asins):
    items = [
        {
            "asin": asin,
            "title": f"Title {asin}",
            "content_delivery_type": "SinglePartBook",
            "has_children": False,
            "asset_details": [{"name": "Dolby", "is_spatial": True}],
        }
        for asin in asins
    ]
    plain = {
        "asin": "PLAIN",
        "title": "Plain title",
        "content_delivery_type": "SinglePartBook",
        "has_children": False,
        "asset_details": [{"name": "audio-discovery"}],
    }

    async def fake_from_api_full_sync(cls, api_client, **request_params):
        return Library({"items": [*items, plain]}, api_client=api_client)

    return fake_from_api_full_sync


@pytest.fixture
def session(monkeypatch):
    """A session whose config file exists but says nothing."""
    session = Session()
    session.app_dir.mkdir(parents=True, exist_ok=True)
    (session.app_dir / "config.toml").write_text(
        '[APP]\nprimary_profile = "test"\n\n[profile.test]\n'
        'auth_file = "test.json"\ncountry_code = "us"\n'
    )
    return session


@pytest.fixture
def run_spatial(monkeypatch):
    """Download `--spatial` against fakes; returns what the fakes saw."""
    state = SimpleNamespace(
        phone=FakePhone(),
        licenses={},
        license_requests=[],
        downloads=[],
        media={},
        mp4=None,
    )

    class Client(FakeApiClient):
        def __init__(self):
            super().__init__(state.licenses)

    async def fake_license(client, asin):
        state.license_requests.append(asin)
        if asin not in state.licenses:
            raise RuntimeError("license Denied")
        return {
            "license_response": "https://example.invalid/manifest.mpd",
            "content_metadata": {"chapter_info": {"chapters": []}},
        }

    def fake_manifest(url):
        return SimpleNamespace(
            media_url="https://example.invalid/media.mp4",
            pssh="cHNzaA==",
            codec="ec-3",
            duration_s=60.0,
        )

    def fake_download_media(url, target, progress=None):
        target.write_bytes(b"encryptedList" * 100)
        if progress is not None:
            progress(target.stat().st_size, target.stat().st_size)
        state.downloads.append(url)

    def fake_parse(data):
        state.mp4 = SimpleNamespace(
            key_id="4886d69248b67eb2e37b34deb011af61",
            frame_size=3072,
            samples=SimpleNamespace(__len__=lambda self: 2)
            and [SimpleNamespace(iv=1), SimpleNamespace(iv=1 + 192)],
            continuous_counter=lambda: True,
            runs=lambda: [[0, 2]],
        )
        return state.mp4

    monkeypatch.setattr(Session, "get_client", lambda self, **kw: Client())
    monkeypatch.setattr(
        Library, "from_api_full_sync", classmethod(spatial_library("BOOK"))
    )
    monkeypatch.setattr(cmd_download, "request_spatial_license", fake_license)
    monkeypatch.setattr(cmd_download, "fetch_manifest", fake_manifest)
    monkeypatch.setattr(cmd_download, "media_size", lambda url: 1300)
    monkeypatch.setattr(cmd_download, "download_media", fake_download_media)
    monkeypatch.setattr(cmd_download, "parse_cenc_mp4", fake_parse)
    monkeypatch.setattr(
        cmd_download, "remux_clear", lambda data, plain, size: b"clear-mp4"
    )
    monkeypatch.setattr(cmd_download, "SpatialDownloader", lambda serial: state.phone)
    cmd_download.counter._spatial = 0
    state.run = lambda tmp_path, *extra: CliRunner().invoke(
        cmd_download.cli,
        [
            "--asin",
            "BOOK",
            "--output-dir",
            str(tmp_path),
            "--filename-mode",
            "ascii",
            "--chapter-type",
            "flat",
            "--spatial",
            "--device",
            "PHONE",
            *extra,
        ],
        obj=Session(),
    )
    return state


def test_spatial_is_archived_through_the_phone(run_spatial, tmp_path):
    run_spatial.licenses["BOOK"] = True

    result = run_spatial.run(tmp_path)

    assert result.exception is None, result.output
    assert run_spatial.license_requests == ["BOOK"]
    assert run_spatial.downloads == ["https://example.invalid/media.mp4"]
    assert run_spatial.phone.decrypted == [
        ("BOOK", 1300, "4886d69248b67eb2e37b34deb011af61")
    ]
    assert [cmd for cmd, _ in run_spatial.phone.helper.calls] == [
        "challenge",
        "response",
    ]
    assert run_spatial.phone.closed, "the helper must be closed after the run"
    target = tmp_path / "Title_BOOK.mp4"
    assert target.read_bytes() == b"clear-mp4"
    sidecar = json.loads(target.with_suffix(".spatial.json").read_text())
    assert sidecar["asin"] == "BOOK"
    assert sidecar["frames"] == 2
    assert sidecar["kid"] == "4886d69248b67eb2e37b34deb011af61"
    assert cmd_download.counter.spatial == 1


def test_a_title_without_spatial_audio_is_skipped_not_failed(run_spatial, tmp_path):
    result = run_spatial.run(tmp_path)

    assert result.exception is None, result.output
    assert run_spatial.license_requests == ["BOOK"]
    assert run_spatial.downloads == []
    assert not list(tmp_path.iterdir())
    assert run_spatial.phone.closed


def test_an_existing_archive_is_left_alone(run_spatial, tmp_path):
    target = tmp_path / "Title_BOOK.mp4"
    target.write_bytes(b"earlier archive")

    result = run_spatial.run(tmp_path)

    assert result.exception is None, result.output
    assert run_spatial.license_requests == [], "no license request for a finished title"
    assert target.read_bytes() == b"earlier archive"


def test_overwrite_replaces_an_existing_archive(run_spatial, tmp_path):
    run_spatial.licenses["BOOK"] = True
    target = tmp_path / "Title_BOOK.mp4"
    target.write_bytes(b"earlier archive")

    result = run_spatial.run(tmp_path, "--overwrite")

    assert result.exception is None, result.output
    assert target.read_bytes() == b"clear-mp4"


def test_corrupt_plaintext_from_the_phone_is_an_error(
    run_spatial, tmp_path, monkeypatch, caplog
):
    run_spatial.licenses["BOOK"] = True

    def damaged(self, asin, encrypted, plain, mp4, on_event=None):  # noqa: PLR0917 (mirrors the real signature)
        plain.write_bytes(b"\x00" * 3072 * 2)
        return {"elapsedMs": 1, "syncBad": 2, "errors": 0}

    monkeypatch.setattr(FakePhone, "decrypt", damaged)

    result = run_spatial.run(tmp_path)

    assert isinstance(result.exception, AudibleCliException)
    assert "frames lack the E-AC-3 syncword" in caplog.text
    assert not (tmp_path / "Title_BOOK.mp4").exists()
    assert run_spatial.phone.closed


def test_all_only_queues_titles_audible_marks_as_spatial(
    run_spatial, monkeypatch, tmp_path
):
    queued = []

    async def recording(**kwargs):
        queued.append(kwargs["item"].asin)

    monkeypatch.setattr(cmd_download, "download_spatial", recording)
    result = CliRunner().invoke(
        cmd_download.cli,
        [
            "--all",
            "--spatial",
            "--output-dir",
            str(tmp_path),
            "--filename-mode",
            "ascii",
            "--chapter-type",
            "flat",
            "--device",
            "PHONE",
        ],
        obj=Session(),
    )

    assert result.exception is None, result.output
    assert queued == ["BOOK"], "the plain title must not be offered as spatial"


def test_spatial_and_other_formats_queue_independently(
    run_spatial, monkeypatch, tmp_path
):
    spatial_jobs, covers = [], []

    async def recording(**kwargs):
        spatial_jobs.append(kwargs["item"].asin)

    async def fake_cover(**kwargs):
        covers.append(kwargs["item"].asin)

    monkeypatch.setattr(cmd_download, "download_spatial", recording)
    monkeypatch.setattr(cmd_download, "download_cover", fake_cover)
    result = CliRunner().invoke(
        cmd_download.cli,
        [
            "--asin",
            "BOOK",
            "--spatial",
            "--cover",
            "--output-dir",
            str(tmp_path),
            "--filename-mode",
            "ascii",
            "--chapter-type",
            "flat",
            "--device",
            "PHONE",
        ],
        obj=Session(),
    )

    assert result.exception is None, result.output
    assert spatial_jobs == ["BOOK"] and covers == ["BOOK"]


def test_no_format_message_names_spatial(tmp_path, session, monkeypatch):
    monkeypatch.setattr(Session, "get_client", lambda self, **kw: FakeApiClient({}))
    result = CliRunner().invoke(
        cmd_download.cli, ["--output-dir", str(tmp_path)], obj=session
    )
    assert result.exit_code != 0
    assert "--spatial" in result.output


def test_the_real_downloader_shares_one_helper_and_never_deadlocks(
    monkeypatch, tmp_path
):
    """`decrypt()` runs under the downloader's lock and still reaches the helper."""
    started, pushed, calls = [], [], []

    class Helper:
        serial = "PHONE"

        def start(self):
            started.append(True)
            return {"securityLevel": "L1", "version": "15.0.0"}

        def call(self, cmd, on_event=None, **kwargs):
            calls.append(cmd)
            return {"elapsedMs": 1, "syncBad": 0, "errors": 0}

        def push(self, local, remote):
            pushed.append(remote)

        def pull(self, remote, local):
            local.write_bytes(FRAME * 2)

        def shell(self, command):
            return ""

        def close(self):
            calls.append("close")

    monkeypatch.setattr(cmd_download, "L1Device", lambda serial: Helper())
    downloader = cmd_download.SpatialDownloader("PHONE")
    encrypted, plain = tmp_path / "in.mp4", tmp_path / "out.ec3"
    encrypted.write_bytes(b"x")
    mp4 = SimpleNamespace(
        key_id="kid",
        frame_size=3072,
        samples=[SimpleNamespace(iv=1), SimpleNamespace(iv=193)],
        runs=lambda: [[0, 2]],
    )

    # A deadlock here would hang the test; the thread is abandoned instead.
    result = {}
    worker = threading.Thread(
        target=lambda: result.update(downloader.decrypt("BOOK", encrypted, plain, mp4))
    )
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "decrypt() deadlocked on the helper lock"

    assert started == [True], "the helper is started once"
    assert result["syncBad"] == 0
    assert pushed == [f"{cmd_download.REMOTE_DIR}/BOOK.mp4"]
    assert plain.read_bytes() == FRAME * 2
    assert calls[-1] == "close" or downloader._device is not None
    downloader.close()
    assert calls[-1] == "close"


def test_the_real_downloader_refuses_a_phone_without_l1(monkeypatch):
    class Helper:
        serial = "PHONE"

        def start(self):
            return {"securityLevel": "L3", "version": "15.0.0"}

        def close(self):
            self.closed = True

    helper = Helper()
    monkeypatch.setattr(cmd_download, "L1Device", lambda serial: helper)
    downloader = cmd_download.SpatialDownloader("PHONE")
    with pytest.raises(cmd_download.L1DeviceError, match="does not report Widevine L1"):
        downloader.device()
    assert helper.closed
