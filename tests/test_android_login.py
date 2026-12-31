"""Exercise the login against a fake Amazon and the installed Audible library."""

from __future__ import annotations

import base64
import json
import os
from unittest import mock

import httpx
import pytest
import rsa
from audible import Authenticator
from click.testing import CliRunner
from helpers import library_item
from pyasn1.codec.der.encoder import encode
from pyasn1.type import univ

from audible_cli import _android_login
from audible_cli._android_login import AndroidLoginError, android_login
from audible_cli.cli import cli
from audible_cli.cmds import cmd_manage
from audible_cli.config import Session
from audible_cli.exceptions import AudibleCliException, ProfileAlreadyExists
from audible_cli.utils import build_auth_file, detect_auth_file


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


def registration(key, *, name="android", **extensions):
    tokens = {
        "bearer": {
            "access_token": "Atna|example",
            "refresh_token": "Atnr|example",
            "expires_in": "3600",
        },
        "mac_dms": {
            "adp_token": "{enc:a}{key:b}{iv:c}{name:" + name + "}{serial:Mg==}",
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


@pytest.fixture
def session():
    session = Session()
    (session.app_dir / "config.toml").write_text("[APP]\n")
    return session


PROFILE = ["profile", "add", "-P", "me", "-cc", "us", "-f", "android.json"]


@pytest.mark.parametrize(
    ("options", "answers", "password"),
    [
        ([], "local\nlocal\n", "local"),
        (["-p", ""], "", None),
        (["-p", "local"], "", "local"),
    ],
)
def test_new_profile_uses_the_auth_file_password(
    *, session, amazon, clock, keys, options, answers, password
):
    amazon.side_effect = [httpx.Response(200, json=PAIR), registration(keys[0])]
    result = CliRunner().invoke(
        cmd_manage.cli,
        [*PROFILE, "--android", "--is-primary", *options],
        obj=session,
        input=answers,
    )
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    assert "audible username" not in result.stderr
    assert ("password for the auth file" in result.stderr) == bool(answers)
    path = session.app_dir / "android.json"
    assert detect_auth_file(path) == ("json" if password else "plain")
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    reloaded = Session()
    assert reloaded.config.primary_profile == "me"
    assert reloaded.get_auth_for_profile("me", password).locale.country_code == "us"


def test_duplicate_profile_is_rejected_before_prompt_or_registration(session, amazon):
    session.config.add_profile("me", "first.json", "de")
    original = session.config.filename.read_bytes()
    result = CliRunner().invoke(cmd_manage.cli, [*PROFILE, "--android"], obj=session)
    assert isinstance(result.exception, ProfileAlreadyExists)
    assert not result.output
    amazon.assert_not_called()
    assert not (session.app_dir / "android.json").exists()
    assert session.config.filename.read_bytes() == original


def test_existing_auth_file_is_reused_without_login_or_prompt(session, amazon):
    path = session.app_dir / "android.json"
    path.write_text("existing registration")
    result = CliRunner().invoke(cmd_manage.cli, [*PROFILE, "--android"], obj=session)
    assert result.exit_code == 0, result.output
    assert "password" not in result.stderr
    amazon.assert_not_called()
    assert Session().config.get_profile_option("me", "auth_file") == "android.json"
    assert path.read_text() == "existing registration"


def test_profile_add_still_requires_an_existing_auth_file_without_android(session):
    result = CliRunner().invoke(cmd_manage.cli, PROFILE, obj=session)
    assert isinstance(result.exception, AudibleCliException)
    assert "does not exist" in str(result.exception)
    assert not session.config.has_profile("me")


@pytest.mark.parametrize(
    "flags",
    [
        ["--external-login"],
        ["--with-username"],
        ["--audible-username", "someone"],
        ["--audible-password", "secret"],
    ],
)
def test_conflicting_logins_fail_before_any_prompt(session, flags, amazon):
    result = CliRunner().invoke(
        cmd_manage.cli,
        ["auth-file", "add", "-f", "test.json", "-cc", "us", "--android", *flags],
        obj=session,
    )
    assert result.exit_code == 2
    assert flags[0] in result.stderr
    assert "password for the auth file" not in result.stderr
    amazon.assert_not_called()


def test_device_code_can_be_used_without_adding_a_profile(session, amazon, clock, keys):
    amazon.side_effect = [httpx.Response(200, json=PAIR), registration(keys[0])]
    result = CliRunner().invoke(
        cli,
        [
            "manage",
            "auth-file",
            "add",
            "-f",
            "android.json",
            "-cc",
            "us",
            "-p",
            "",
            "--android",
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    assert "audible username" not in result.stderr
    assert "audible password" not in result.stderr
    assert (
        Authenticator.from_file(session.app_dir / "android.json").locale.country_code
        == "us"
    )
    assert not Session().config.data["profile"]


def test_declining_an_existing_file_registers_the_new_one(amazon, clock, keys):
    path = Session().app_dir / "audible.json"
    path.write_text("leave this file alone")
    amazon.side_effect = [httpx.Response(200, json=PAIR), registration(keys[0])]
    result = CliRunner().invoke(
        cli, ["quickstart"], input="\nus\n\nn\nnew.json\nn\n\ny\n"
    )
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    assert "Android device code" in result.stderr
    assert "audible_password" not in result.stderr
    assert path.read_text() == "leave this file alone"
    assert Session().auth.locale.country_code == "us"


def test_login_error_leaves_no_profile_or_secrets(session, amazon, clock):
    amazon.side_effect = [
        httpx.Response(200, json=PAIR),
        httpx.Response(403, json={"error": {"message": PAIR["private_code"]}}),
    ]
    result = CliRunner().invoke(
        cmd_manage.cli, [*PROFILE, "--android", "-p", ""], obj=session
    )
    assert isinstance(result.exception, AndroidLoginError)
    assert PAIR["private_code"] not in result.output + str(result.exception)
    assert list(session.app_dir.iterdir()) == [session.config.filename]
    assert not session.config.has_profile("me")
    assert not Session().config.has_profile("me")


def test_two_profiles_sign_separate_library_requests(amazon, clock, keys, monkeypatch):
    # Exercise the same CLI boundary as a shell user. Only the network and
    # the optional automatic browser are replaced.
    monkeypatch.setattr(
        "audible_cli.utils.playwright_external_login_url_callback",
        mock.Mock(side_effect=ImportError),
    )
    iphone = registration(
        keys[1], name="iphone", device_info={"device_name": "iPhone"}, customer_info={}
    )
    amazon.side_effect = [
        httpx.Response(200, json=PAIR),
        registration(keys[0]),
        iphone,
    ]
    runner = CliRunner()

    def run(*args, answers=None):
        result = runner.invoke(cli, args, input=answers)
        assert result.exit_code == 0, result.output
        return result

    run("quickstart", answers="android\nus\n\nn\ny\ny\n")
    response = run(
        "manage",
        "auth-file",
        "add",
        "--external-login",
        "-cc",
        "us",
        "-f",
        "ios.json",
        "-p",
        "",
        answers="https://www.amazon.com/ap/maplanding?openid.oa2.authorization_code=private-code\n",
    )
    assert "private-code" not in response.output
    run("manage", "profile", "add", "-P", "iphone", "-cc", "us", "-f", "ios.json")
    assert Session().config.primary_profile == "android"
    assert Session().auth.device_private_key.startswith("-----BEGIN PRIVATE KEY-----")
    assert Session().get_auth_for_profile("iphone").device_private_key == keys[1]

    items = [library_item(f"BOOK{i:02}") for i in range(13)]

    def library_page(request):
        assert request.url.path.endswith("/library")
        assert request.headers["x-adp-signature"]
        page = int(request.url.params["page"])
        size = int(request.url.params["num_results"])
        assert size == 10
        return httpx.Response(
            200,
            headers={"total-count": str(len(items))},
            json={"items": items[(page - 1) * size : page * size]},
        )

    transport = mock.AsyncMock(side_effect=library_page)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    for name in ("android", "iphone"):
        transport.reset_mock()
        result = run("-P", name, "library", "list", "--page-size", "10")
        assert result.stdout.splitlines() == [
            f"{item['asin']}: {item['title']}" for item in items
        ]
        assert transport.await_count == 2
        for call in transport.await_args_list:
            assert "{name:" + name + "}" in call.args[0].headers["x-adp-token"]
