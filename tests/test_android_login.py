"""Android-profile device-code login: wire format and CLI wiring.

Amazon is replaced by a fake so no network is touched.
"""

from __future__ import annotations

import base64

import httpx
import pytest
from audible.localization import Locale
from click.testing import CliRunner

from audible_cli import _android_login
from audible_cli.cmds import cmd_manage
from audible_cli.config import Session


def _response(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(
        status, json=payload, request=httpx.Request("POST", "https://api.amazon.com/x")
    )


# A PKCS#8 RSA key as bare base64, the way Android registrations return it.
DER_B64 = base64.b64encode(b"\x30\x82\x02\x4d\x02\x01\x00" + b"\x00" * 40).decode()


def test_normalize_private_key_wraps_bare_der_in_pem():
    pem = _android_login.normalize_private_key(DER_B64)
    assert pem.startswith("-----BEGIN PRIVATE KEY-----\n")
    assert pem.rstrip().endswith("-----END PRIVATE KEY-----")
    assert "".join(pem.split("\n")[1:-2]) == DER_B64


def test_normalize_private_key_keeps_pem():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----"
    assert _android_login.normalize_private_key(pem) == pem + "\n"


def test_registration_credentials(monkeypatch):
    monkeypatch.setattr(_android_login.time, "time", lambda: 1000.0)
    serial = "S" * 40
    response = _response(200, {"response": {"success": {
        "tokens": {
            "bearer": {"access_token": "at", "refresh_token": "rt", "expires_in": 3600},
            "mac_dms": {"adp_token": "adp", "device_private_key": DER_B64},
            "website_cookies": [{"Name": "x", "Value": '"y"'}],
        },
        "extensions": {"device_info": {"device_serial_number": serial}},
    }}})
    creds = _android_login.registration_credentials(response, serial)
    assert creds["access_token"] == "at"  # noqa: S105 (a fake token)
    assert creds["expires"] == 4600.0
    assert creds["website_cookies"] == {"x": "y"}
    assert creds["device_private_key"].startswith("-----BEGIN PRIVATE KEY-----")


def test_registration_rejects_other_device():
    serial = "S" * 40
    response = _response(200, {"response": {"success": {
        "tokens": {"bearer": {"access_token": "a", "refresh_token": "r", "expires_in": 1},
                  "mac_dms": {"adp_token": "d", "device_private_key": DER_B64}},
        "extensions": {"device_info": {"device_serial_number": "other"}},
    }}})
    with pytest.raises(_android_login.AndroidLoginError, match="another device"):
        _android_login.registration_credentials(response, serial)


def test_device_code_flow_polls_until_confirmed(monkeypatch):
    posts = []
    answers = [
        _response(200, {"public_code": "ABCDE", "private_code": "p",
                        "expires_in": 600, "polling_interval_in_seconds": 1}),
        _response(401, {"error": "unauthorized"}),
        _response(200, {"response": {"success": {"tokens": {
            "bearer": {"access_token": "a", "refresh_token": "r", "expires_in": 3600},
            "mac_dms": {"adp_token": "d", "device_private_key": DER_B64}}}}}),
    ]
    monkeypatch.setattr(_android_login.time, "sleep", lambda s: None)
    monkeypatch.setattr(_android_login, "_post",
                        lambda url, body, headers: (posts.append((url, body)), answers.pop(0))[1])
    lines = []
    say = lambda *a, **k: lines.append(" ".join(str(x) for x in a))  # noqa: E731
    response = _android_login.device_code_registration(Locale("us"), "S" * 40, say)
    assert "success" in response.json()["response"]
    assert posts[0][0].endswith("/auth/create/codepair")
    assert posts[0][1]["code_data"]["device_type"] == _android_login.DEVICE_TYPE
    register = posts[1][1]
    assert register["registration_data"]["app_name"] == "com.audible.application"
    assert register["registration_data"]["device_serial"] == "S" * 40
    assert register["auth_data"]["code_pair"] == {"public_code": "ABCDE", "private_code": "p"}
    assert any("ABCDE" in line for line in lines)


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
        ["auth-file", "add", "-f", "iphone.json", "-cc", "us", "-p", "",
         "-au", "someone@example.com", "-ap", "secret"],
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
