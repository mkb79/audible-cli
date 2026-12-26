"""Exercise the login against a fake Amazon and the installed Audible library."""

from __future__ import annotations

import base64
import json
from unittest import mock

import httpx
import pytest
import rsa
from audible import Authenticator
from click.testing import CliRunner
from pyasn1.codec.der.encoder import encode
from pyasn1.type import univ

from audible_cli import _android_login
from audible_cli._android_login import AndroidLoginError, android_login
from audible_cli.cmds import cmd_manage
from audible_cli.config import Session
from audible_cli.utils import build_auth_file


PAIR = {
    "public_code": "ABCDE",
    "private_code": "private-test-code",
    "expires_in": 600,
    "polling_interval_in_seconds": 2,
}


@pytest.fixture(scope="module")
def keys():
    """One disposable RSA key, in each format returned by registration."""
    _, key = rsa.newkeys(1024)
    algorithm = univ.Sequence()
    algorithm[0] = univ.ObjectIdentifier("1.2.840.113549.1.1.1")
    algorithm[1] = univ.Null("")
    info = univ.Sequence()
    info[0] = univ.Integer(0)
    info[1] = algorithm
    info[2] = univ.OctetString(key.save_pkcs1("DER"))
    return base64.b64encode(encode(info)).decode(), key.save_pkcs1().decode()


def registration(key, **extensions):
    tokens = {
        "bearer": {
            "access_token": "Atna|example",
            "refresh_token": "Atnr|example",
            "expires_in": "3600",
        },
        "mac_dms": {
            "adp_token": "{enc:a}{key:b}{iv:c}{name:d}{serial:Mg==}",
            "device_private_key": key,
        },
        "website_cookies": [{"Name": "x", "Value": '"y"'}],
    }
    success = {"tokens": tokens, "extensions": extensions}
    return httpx.Response(200, json={"response": {"success": success}})


@pytest.fixture
def amazon(monkeypatch):
    """Only replace the transport. Keep the client, URLs and serialization real."""
    transport = mock.Mock()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", transport)
    return transport


@pytest.fixture
def clock(monkeypatch):
    fake = mock.Mock()
    fake.monotonic.return_value = 0
    fake.time.return_value = 1000

    def advance(seconds):
        fake.monotonic.return_value += seconds

    fake.sleep.side_effect = advance
    monkeypatch.setattr(_android_login, "time", fake)
    return fake


@pytest.mark.parametrize("password", [None, "file password"])
@pytest.mark.parametrize("format_index", [0, 1], ids=["pkcs8", "rsa-pem"])
def test_registration_can_be_saved_reopened_and_used(
    *, tmp_path, keys, format_index, password, amazon, clock, capsys
):
    # The optional device name can be absent. Even then, the file has to
    # reach disk and sign a request with the library's selected provider.
    amazon.side_effect = [
        httpx.Response(200, json=PAIR),
        httpx.Response(401, json={"error": "unauthorized"}),
        registration(keys[format_index]),
    ]
    path = tmp_path / "auth.json"
    build_auth_file(str(path), None, None, "de", file_password=password, android=True)
    auth = Authenticator.from_file(path, password=password)
    assert auth.locale.country_code == "de"
    assert auth.expires == 4600
    assert auth.website_cookies == {"x": "y"}
    request = httpx.Request("GET", "https://example.invalid/library")
    signed = next(auth.auth_flow(request))
    assert signed.headers["x-adp-signature"]
    output = capsys.readouterr()
    assert not output.out
    assert "https://www.amazon.de/code" in output.err
    assert PAIR["public_code"] in output.err
    assert PAIR["private_code"] not in output.err
    assert "Atnr|" not in output.err
    assert keys[format_index] not in output.err

    create, poll, confirmed = [call.args[0] for call in amazon.call_args_list]
    assert create.url == "https://api.amazon.de/auth/create/codepair"
    assert poll.url == "https://api.amazon.de/auth/register"
    assert poll.content == confirmed.content
    assert poll.headers["x-amzn-identity-auth-domain"] == "api.amazon.de"
    device = json.loads(create.content)["code_data"]
    register = json.loads(poll.content)
    assert register["registration_data"]["device_type"] == device["device_type"]
    assert register["registration_data"]["device_serial"] == device["device_serial"]
    assert register["auth_data"]["code_pair"] == {
        "public_code": PAIR["public_code"],
        "private_code": PAIR["private_code"],
    }


def test_polling_honours_backoff_then_resumes_the_normal_interval(amazon, clock, keys):
    amazon.side_effect = [
        httpx.Response(200, json=PAIR),
        httpx.ConnectError("offline"),
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "21"}),
        httpx.Response(401, json={"response": {"error": {"code": "Unauthorized"}}}),
        registration(keys[0]),
    ]
    android_login("us")
    assert clock.sleep.call_args_list == [mock.call(s) for s in (2, 4, 8, 21, 2)]


def test_expiry_stops_polling_even_during_backoff(amazon, clock):
    amazon.side_effect = [
        httpx.Response(200, json={**PAIR, "expires_in": 5}),
        httpx.Response(429, headers={"Retry-After": "90"}),
    ]
    with pytest.raises(AndroidLoginError, match="expired"):
        android_login("us")
    assert clock.monotonic() == 5
    assert amazon.call_count == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.ConnectError("unavailable"),
        httpx.Response(500, text="unavailable"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={**PAIR, "private_code": ""}),
        httpx.Response(200, json={**PAIR, "expires_in": "nan"}),
        httpx.Response(200, json={**PAIR, "polling_interval_in_seconds": False}),
    ],
)
def test_invalid_code_pair_does_not_start_polling(amazon, clock, response):
    amazon.side_effect = [response]
    with pytest.raises(AndroidLoginError):
        android_login("us")
    clock.sleep.assert_not_called()


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(401, json={"error": "invalid_request"}), "rejected"),
        (httpx.Response(200, json={"response": {"success": {}}}), "credentials"),
        (registration(None), "credentials"),
        (registration("AAAA"), "private key"),
        (
            registration("AAAA", device_info={"device_serial_number": "other"}),
            "another device",
        ),
    ],
)
def test_bad_registration_never_writes_an_auth_file(
    amazon, clock, response, reason, tmp_path
):
    amazon.side_effect = [httpx.Response(200, json=PAIR), response]
    path = tmp_path / "new.json"
    with pytest.raises(AndroidLoginError, match=reason):
        build_auth_file(path, None, None, "us", android=True)
    assert not path.exists()


def test_cli_android_flag_skips_credentials(monkeypatch):
    calls = {}
    monkeypatch.setattr(cmd_manage, "build_auth_file", lambda **kw: calls.update(kw))
    session = Session()
    session.app_dir.mkdir(parents=True, exist_ok=True)
    (session.app_dir / "config.toml").write_text("[APP]\n")
    runner = CliRunner()
    result = runner.invoke(
        cmd_manage.cli,
        ["auth-file", "add", "-f", "android.json", "-cc", "us", "-p", "", "--android"],
        obj=session,
    )
    assert result.exit_code == 0, result.output
    assert calls["android"] is True
    assert calls["username"] is None and calls["password"] is None


def test_cli_default_login_still_asks_for_credentials(monkeypatch):
    calls = {}
    monkeypatch.setattr(cmd_manage, "build_auth_file", lambda **kw: calls.update(kw))
    session = Session()
    session.app_dir.mkdir(parents=True, exist_ok=True)
    (session.app_dir / "config.toml").write_text("[APP]\n")
    runner = CliRunner()
    result = runner.invoke(
        cmd_manage.cli,
        [
            "auth-file",
            "add",
            "-f",
            "iphone.json",
            "-cc",
            "us",
            "-p",
            "",
            "-au",
            "someone@example.com",
            "-ap",
            "secret",
        ],
        obj=session,
    )
    assert result.exit_code == 0, result.output
    assert calls["android"] is False
    assert calls["username"] == "someone@example.com"


def test_profile_add_android_creates_the_auth_file(monkeypatch):
    # `profile add --android` is the one-command form: when the auth file does
    # not exist yet, the Android login creates it before the profile is added.
    calls = {}

    def fake_build(**kw):
        calls.update(kw)
        kw["filename"].write_text("{}")

    monkeypatch.setattr(cmd_manage, "build_auth_file", fake_build)
    session = Session()
    session.app_dir.mkdir(parents=True, exist_ok=True)
    (session.app_dir / "config.toml").write_text("[APP]\n")
    result = CliRunner().invoke(
        cmd_manage.cli,
        ["profile", "add", "-P", "me", "-cc", "us", "-f", "android.json", "--android"],
        obj=session,
    )
    assert result.exit_code == 0, result.output
    assert calls["android"] is True
    assert calls["filename"].name == "android.json"
    assert session.config.has_profile("me")
    assert session.config.get_profile_option("me", "auth_file") == "android.json"


def test_profile_add_still_requires_an_existing_auth_file_without_android(monkeypatch):
    session = Session()
    session.app_dir.mkdir(parents=True, exist_ok=True)
    (session.app_dir / "config.toml").write_text("[APP]\n")
    result = CliRunner().invoke(
        cmd_manage.cli,
        ["profile", "add", "-P", "me", "-cc", "us", "-f", "missing.json"],
        obj=session,
    )
    assert result.exit_code != 0
    assert not session.config.has_profile("me")
