"""Android-profile device-code login.

Why this exists: ``audible`` registers a device with the iPhone app profile.
Since about October 2026 Audible answers ``licenserequest`` from
iPhone-registered devices with ``Denied`` (``CustomerThrottled``) across whole
libraries (LibationOrg/Libation#2110, mkb79/Audible#909), and Widevine
licenses for spatial audio are only issued to Android-profile registrations
anyway. Android-profile registrations keep working.

The login itself uses Amazon's device-code flow (the same one the apps use
when you "register a device with a code"): the CLI asks Amazon for a code
pair, you confirm the short code at ``https://www.amazon.<domain>/code`` in a
browser that is signed in to your Audible account, and the CLI polls until
Amazon registers the device. No password is ever typed into the terminal.

Adapted from mkb79's audible-cli test-login plugin and the device-code login
proposed in mkb79/Audible#906.
"""

from __future__ import annotations

import base64
import math
import secrets
import string
import time
from typing import Any

import httpx
from audible import Authenticator
from audible.localization import Locale


# The Audible for Android app profile (values cross-checked against the
# current Android APK and the working community scripts).
DEVICE_TYPE = "A10KISP2GWF0E4"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10; SM-G960U1) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
    "Chrome/126.0.0.0 Mobile Safari/537.36"
)
REGISTRATION_DATA = {
    "domain": "DeviceLegacy",
    "app_version": "141028",
    "device_type": DEVICE_TYPE,
    "device_name": "%FIRST_NAME%%FIRST_NAME_POSSESSIVE_STRING%%DUPE_STRATEGY_1ST%Audible for Android",
    "os_version": (
        "samsung/starqlteue/starqlteue:10/QP1A.190711.020/G960U1UES9FVD1:user/release-keys"
    ),
    "software_version": "130050002",
    "device_model": "SM-G960U1",
    "app_name": "com.audible.application",
}
CODE_PAIR_TOKEN_TYPES = ["bearer", "mac_dms", "website_cookies"]
TIMEOUT = httpx.Timeout(25.0)


class AndroidLoginError(RuntimeError):
    """Amazon refused the device-code login, or answered unexpectedly."""


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _amazon_error(response: httpx.Response) -> tuple[str | None, str | None]:
    data = _json_object(response)
    nested = data.get("response")
    error = data.get("error", nested.get("error") if isinstance(nested, dict) else None)
    if isinstance(error, str):
        description = data.get("error_description")
        return error, description if isinstance(description, str) else None
    if isinstance(error, dict):
        code = next(
            (error[key] for key in ("code", "error_code", "error", "type")
             if isinstance(error.get(key), str)),
            None,
        )
        message = error.get("message")
        return code, message
    return None, None


def _describe(response: httpx.Response) -> str:
    code, message = _amazon_error(response)
    parts = (f"HTTP {response.status_code}", code, message)
    return " ".join(" ".join(part for part in parts if part).split())


def _positive_number(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
        raise AndroidLoginError(f"Amazon's response has an invalid {field}.")
    return number


def _retry_delay(response: httpx.Response | None, interval: float, failures: int) -> float:
    delay = min(60.0, interval * 2.0 ** min(failures, 4))
    if response is not None:
        try:
            retry_after = float(response.headers.get("retry-after", "0"))
        except ValueError:
            retry_after = 0.0
        if math.isfinite(retry_after):
            delay = max(delay, retry_after)
    return max(interval, delay)


def build_device_serial() -> str:
    # 40 ASCII letters+digits: 32-char UUID serials are refused ADRM licenses
    # with AYCL/CustomerThrottled (mkb79/Audible#909).
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(40))


def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
    with httpx.Client(timeout=TIMEOUT) as client:
        return client.post(url, json=body, headers=headers)


def device_code_registration(
    locale: Locale,
    serial: str,
    say,
    poll_until_confirmed: bool = True,
) -> httpx.Response:
    """Create a code pair, show the code and poll until the device is registered.

    With ``poll_until_confirmed=False`` only the code pair is created and the
    function returns the polling *state* instead of a response (used by tests
    and by callers that want to drive the polling themselves).
    """
    domain = locale.domain
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "x-amzn-identity-auth-domain": f"api.amazon.{domain}",
    }
    response = _post(
        f"https://api.amazon.{domain}/auth/create/codepair",
        {
            "code_data": {"device_serial": serial, "device_type": DEVICE_TYPE, "domain": "Device"},
            "code_properties": {"code_duration": "600", "code_length": "5"},
        },
        headers,
    )
    if response.status_code != 200 or _amazon_error(response)[0] is not None:
        raise AndroidLoginError(
            f"Amazon refused to create a device code ({_describe(response)})."
        )
    data = _json_object(response)
    public_code, private_code = data.get("public_code"), data.get("private_code")
    if not (isinstance(public_code, str) and public_code) or not (
        isinstance(private_code, str) and private_code
    ):
        raise AndroidLoginError("Amazon's response lacks the device code.")

    started = time.monotonic()
    expires_at = started + _positive_number(data.get("expires_in"), "expires_in")
    interval = max(
        1.0,
        _positive_number(data.get("polling_interval_in_seconds"), "polling_interval_in_seconds"),
    )
    body = {
        "requested_token_type": CODE_PAIR_TOKEN_TYPES,
        "cookies": {"website_cookies": [], "domain": f".amazon.{domain}"},
        "registration_data": {**REGISTRATION_DATA, "device_serial": serial},
        "auth_data": {
            "code_pair": {"public_code": public_code, "private_code": private_code},
            "use_global_authentication": "true",
        },
        "requested_extensions": ["device_info", "customer_info"],
    }
    minutes = max(1, round((expires_at - time.monotonic()) / 60))
    say()
    say("Open the following URL in a browser signed in to your Audible account,", bold=True)
    say(f"then enter this code to register the device:    {public_code}", bold=True)
    say(f"    https://www.amazon.{domain}/code")
    say(f"The code is valid for about {minutes} minutes. Waiting for confirmation ...")
    if not poll_until_confirmed:
        return {"url": f"https://api.amazon.{domain}/auth/register", "body": body,
                "headers": headers, "expires_at": expires_at, "interval": interval}

    delay, failures = interval, 0
    while True:
        time.sleep(max(0.0, min(delay, expires_at - time.monotonic())))
        if time.monotonic() >= expires_at:
            raise AndroidLoginError("The device code expired before it was confirmed.")
        try:
            response = _post(f"https://api.amazon.{domain}/auth/register", body, headers)
        except httpx.RequestError as exc:
            say(f"Network error, trying again: {exc}")
            failures += 1
            delay = _retry_delay(None, interval, failures)
            continue
        if response.status_code == 429 or 500 <= response.status_code <= 599:
            failures += 1
            delay = _retry_delay(response, interval, failures)
            continue
        nested = _json_object(response).get("response")
        if response.status_code == 200 and isinstance(nested, dict) and "success" in nested:
            return response
        code = _amazon_error(response)[0]
        # 401 "unauthorized" is the normal "not confirmed yet" answer
        if response.status_code == 401 and code is not None and code.lower() == "unauthorized":
            delay, failures = interval, 0
            continue
        raise AndroidLoginError(f"Amazon rejected the device code ({_describe(response)}).")


def normalize_private_key(value: str) -> str:
    """Return the device private key as PEM.

    Android registrations return PKCS#8 DER as bare base64 without PEM framing;
    wrapping that base64 in a ``PRIVATE KEY`` envelope is the PEM form, which
    ``audible``'s crypto providers accept.
    """
    key = value.replace("\\n", "\n").replace("\r\n", "\n").strip()
    if key.startswith("-----BEGIN "):
        return key + "\n"
    try:
        base64.b64decode(key, validate=True)
    except (ValueError, TypeError) as exc:
        raise AndroidLoginError(
            "Amazon returned an unsupported device private-key format."
        ) from exc
    lines = [key[i:i + 64] for i in range(0, len(key), 64)]
    return "-----BEGIN PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END PRIVATE KEY-----\n"


def registration_credentials(response: httpx.Response, serial: str) -> dict[str, Any]:
    nested = _json_object(response).get("response")
    success = nested.get("success") if isinstance(nested, dict) else None
    if response.status_code != 200 or not isinstance(success, dict):
        raise AndroidLoginError(f"The registration was refused ({_describe(response)}).")
    try:
        tokens = success["tokens"]
        bearer, mac_dms = tokens["bearer"], tokens["mac_dms"]
        credentials = {
            "access_token": bearer["access_token"],
            "refresh_token": bearer["refresh_token"],
            "adp_token": mac_dms["adp_token"],
            "device_private_key": normalize_private_key(mac_dms["device_private_key"]),
        }
        lifetime = _positive_number(bearer["expires_in"], "expires_in")
    except (KeyError, TypeError) as exc:
        raise AndroidLoginError("The registration response lacks credentials.") from exc
    if not all(isinstance(value, str) and value for value in credentials.values()):
        raise AndroidLoginError("The registration response lacks credentials.")

    extensions = success.get("extensions")
    extensions = extensions if isinstance(extensions, dict) else {}
    device_info = extensions.get("device_info")
    if isinstance(device_info, dict):
        returned_serial = device_info.get(
            "device_serial_number", device_info.get("device_serial")
        )
        if returned_serial and returned_serial != serial:
            raise AndroidLoginError("The registration belongs to another device.")
    website_cookies = {
        cookie["Name"]: str(cookie["Value"]).replace('"', "")
        for cookie in tokens.get("website_cookies") or []
        if isinstance(cookie, dict) and "Name" in cookie and "Value" in cookie
    }
    return {
        **credentials,
        "expires": time.time() + lifetime,
        "website_cookies": website_cookies or None,
        "store_authentication_cookie": tokens.get("store_authentication_cookie"),
        "device_info": device_info,
        "customer_info": extensions.get("customer_info"),
    }


def android_login(locale: str | Locale, say=print) -> Authenticator:
    """Register an Android-profile device with the device-code login and return an Authenticator."""
    locale = locale if isinstance(locale, Locale) else Locale(locale)
    serial = build_device_serial()
    response = device_code_registration(locale, serial, say)
    credentials = registration_credentials(response, serial)
    auth = Authenticator.from_dict(credentials, locale=locale)
    say("Login succeeded, the Android device is registered.")
    return auth
