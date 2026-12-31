"""Amazon device-code login for Android profiles.

Adapted from mkb79's test-login plugin and mkb79/Audible#906.
"""

from __future__ import annotations

import math
import secrets
import string
import time
from typing import Any

import httpx
from audible import Authenticator
from audible.crypto_provider import get_crypto_providers
from audible.localization import Locale

from ._dialog import say
from .exceptions import AudibleCliException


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


class AndroidLoginError(AudibleCliException):
    """The device-code login did not produce usable credentials."""


def _response_data(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise AndroidLoginError(
            f"Unexpected login response from Amazon (HTTP {response.status_code})."
        )
    return data


def _error_code(data: dict[str, Any]) -> str | None:
    nested = data.get("response")
    error = data.get("error")
    if error is None and isinstance(nested, dict):
        error = nested.get("error")
    if isinstance(error, dict):
        for key in ("code", "error_code", "error", "type"):
            if isinstance(error.get(key), str):
                return error[key]
    return error if isinstance(error, str) else None


def _seconds(data: dict[str, Any], field: str) -> float:
    value = data.get(field)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
        raise AndroidLoginError(f"Amazon returned an invalid {field}.")
    return number


def _retry_delay(delay: float, response: httpx.Response | None) -> float:
    try:
        retry_after = float(response.headers.get("Retry-After", "0")) if response else 0
    except ValueError:
        retry_after = 0
    return max(min(60, 2 * delay), retry_after if math.isfinite(retry_after) else 0)


def _poll(
    client: httpx.Client, body: dict[str, Any], interval: float, deadline: float
) -> dict[str, Any]:
    """Wait for confirmation, respecting both the polling interval and expiry."""
    delay = interval
    while True:
        time.sleep(max(0, min(delay, deadline - time.monotonic())))
        if time.monotonic() >= deadline:
            raise AndroidLoginError("The device code expired. Start the login again.")

        try:
            response = client.post("register", json=body)
        except httpx.TransportError:
            delay = max(interval, _retry_delay(delay, None))
            say(f"Network error during login. Retrying in {delay:g} seconds.")
            continue
        if response.status_code == 429 or response.is_server_error:
            delay = max(interval, _retry_delay(delay, response))
            continue

        data = _response_data(response)
        # Amazon uses this specific 401 while waiting for the browser.
        if (
            response.status_code == 401
            and (_error_code(data) or "").lower() == "unauthorized"
        ):
            delay = interval
            continue
        nested = data.get("response")
        if response.status_code == 200 and isinstance(nested, dict):
            success = nested.get("success")
            if isinstance(success, dict):
                return success
        raise AndroidLoginError(
            f"Amazon rejected the device code (HTTP {response.status_code})."
        )


def _register(client: httpx.Client, domain: str, serial: str) -> dict[str, Any]:
    try:
        response = client.post(
            "create/codepair",
            json={
                "code_data": {
                    "device_serial": serial,
                    "device_type": DEVICE_TYPE,
                    "domain": "Device",
                },
                "code_properties": {"code_duration": "600", "code_length": "5"},
            },
        )
    except httpx.RequestError as exc:
        raise AndroidLoginError(
            "Could not reach Amazon to request a device code."
        ) from exc

    data = _response_data(response)
    if response.status_code != 200 or _error_code(data):
        raise AndroidLoginError(
            f"Amazon refused to create a device code (HTTP {response.status_code})."
        )
    pair = {key: data.get(key) for key in ("public_code", "private_code")}
    if not all(isinstance(code, str) and code.strip() for code in pair.values()):
        raise AndroidLoginError("Amazon's response lacks the device code.")

    expires_in = _seconds(data, "expires_in")
    deadline = time.monotonic() + expires_in
    interval = max(1, _seconds(data, "polling_interval_in_seconds"))
    body = {
        "requested_token_type": CODE_PAIR_TOKEN_TYPES,
        "cookies": {"website_cookies": [], "domain": f".amazon.{domain}"},
        "registration_data": {**REGISTRATION_DATA, "device_serial": serial},
        "auth_data": {"code_pair": pair, "use_global_authentication": "true"},
        "requested_extensions": ["device_info", "customer_info"],
    }
    say(f"Open https://www.amazon.{domain}/code in your browser.")
    say(f"Enter the code {pair['public_code']} to register the device.", bold=True)
    say(f"Waiting for confirmation. The code expires in {expires_in:g} seconds.")
    return _poll(client, body, interval, deadline)


def _private_key(value: str) -> str:
    """Accept PEM or the bare base64 PKCS#8 returned by device registration."""
    key = value.replace("\\n", "\n").replace("\r\n", "\n").strip()
    if key.startswith("-----BEGIN "):
        pem = key + "\n"
    else:
        lines = [key[i : i + 64] for i in range(0, len(key), 64)]
        pem = (
            "-----BEGIN PRIVATE KEY-----\n"
            + "\n".join(lines)
            + "\n-----END PRIVATE KEY-----\n"
        )

    # Authenticator checks the envelope, but only parses the key at first use.
    # Ask the selected provider now, while we can still report a login error.
    try:
        get_crypto_providers().rsa.load_private_key(pem)
    except Exception as exc:
        raise AndroidLoginError(
            "Amazon returned an invalid device private key."
        ) from exc
    return pem


def _authenticator(
    success: dict[str, Any], serial: str, locale: Locale
) -> Authenticator:
    extensions = success.get("extensions")
    if not isinstance(extensions, dict):
        extensions = {}
    device = extensions.get("device_info")
    if not isinstance(device, dict):
        device = None
    elif any(
        device.get(field) and device[field] != serial
        for field in ("device_serial_number", "device_serial")
    ):
        raise AndroidLoginError("The registration belongs to another device.")

    try:
        tokens = success["tokens"]
        bearer, signing = tokens["bearer"], tokens["mac_dms"]
        credentials = {
            "access_token": bearer["access_token"],
            "refresh_token": bearer["refresh_token"],
            "adp_token": signing["adp_token"],
            "device_private_key": signing["device_private_key"],
        }
        if not all(isinstance(v, str) and v.strip() for v in credentials.values()):
            raise AndroidLoginError("The registration response lacks credentials.")
        cookies = {
            c["Name"]: c["Value"].replace('"', "")
            for c in tokens.get("website_cookies") or []
            if isinstance(c, dict)
            and isinstance(c.get("Name"), str)
            and isinstance(c.get("Value"), str)
        }
        credentials["device_private_key"] = _private_key(
            credentials["device_private_key"]
        )
        return Authenticator.from_dict(
            {
                **credentials,
                "expires": time.time() + _seconds(bearer, "expires_in"),
                "website_cookies": cookies or None,
                "store_authentication_cookie": tokens.get(
                    "store_authentication_cookie"
                ),
                "device_info": device,
                "customer_info": extensions.get("customer_info"),
            },
            locale=locale,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise AndroidLoginError(
            "Amazon returned incomplete or invalid credentials."
        ) from exc


def android_login(locale: str | Locale) -> Authenticator:
    """Register a device and hand the credentials to the Audible library."""
    locale = locale if isinstance(locale, Locale) else Locale(locale)
    serial = "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(40)
    )
    host = f"api.amazon.{locale.domain}"
    with httpx.Client(
        base_url=f"https://{host}/auth/",
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "x-amzn-identity-auth-domain": host,
        },
        timeout=TIMEOUT,
    ) as client:
        success = _register(client, locale.domain, serial)
    return _authenticator(success, serial, locale)
