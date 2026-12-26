import logging
import pathlib
import sys

import click
from tabulate import tabulate

from .. import __version__
from .._dialog import ask, confirm, say
from ..config import ConfigFile
from ..constants import AVAILABLE_MARKETPLACES, CONFIG_FILE, DEFAULT_AUTH_FILE_EXTENSION
from ..decorators import pass_session
from ..utils import build_auth_file


logger = logging.getLogger("audible_cli.cmds.cmd_quickstart")


def tabulate_summary(d: dict) -> str:
    head = ["Option", "Value"]
    data = [
        ["profile_name", d.get("profile_name")],
        ["auth_file", d.get("auth_file")],
        ["country_code", d.get("country_code")]
    ]
    if not d.get("use_existing_auth_file"):
        encrypted = "yes" if d.get("auth_file_password") else "no"
        data.append(["encrypt_auth_file", encrypted])
        if d["android"]:
            data.append(["login", "Android device code"])
        elif d["external_login"]:
            data.append(["login", "iPhone browser login"])
        else:
            data.append(["audible_username", d["audible_username"]])

    return tabulate(data, head, tablefmt="pretty", colalign=("left", "left"))


def ask_user(config: ConfigFile):
    d = {}
    welcome_message = (
        f"\nWelcome to the audible-cli {__version__} quickstart utility.")
    say(welcome_message, bold=True)
    say(len(welcome_message) * "=", bold=True)

    intro = """Quickstart creates your configuration and primary profile.
The CLI uses this profile unless you select another one with -P.

Enter the name of an existing auth file to reuse it, or choose a new name
to sign in and register a device.
"""
    say()
    say(intro)

    path = config.dirname.absolute()
    say("Configuration directory", bold=True)
    say(path)

    say()
    say("Please enter values for the following settings (just press Enter "
         "to accept a default value, if one is given in brackets).")

    say()
    d["profile_name"] = ask(
        "Please enter a name for your primary profile",
        default="audible")

    say()
    d["country_code"] = ask(
        "Enter a country code for the profile",
        show_choices=False,
        type=click.Choice(AVAILABLE_MARKETPLACES)
    )

    say()
    d["auth_file"] = ask(
        "Please enter a name for the auth file",
        default=d["profile_name"] + "." + DEFAULT_AUTH_FILE_EXTENSION)

    while (path / d["auth_file"]).exists():
        say()
        say("The auth file already exists in config dir.", bold=True)
        say()

        d["use_existing_auth_file"] = confirm(
            "Should this file be used for the new profile",
            default=False)

        if d["use_existing_auth_file"]:
            logger.info("Use existing auth file for new profile.")

            return d

        say()
        d["auth_file"] = ask(
            "Please enter a new name for the auth file "
            "(or just Enter to exit)",
            default=""
        )
        if not d["auth_file"]:
            sys.exit(1)

    say()
    encrypt_file = confirm(
        "Do you want to encrypt the auth file?",
        default=False)

    if encrypt_file:
        say()
        d["auth_file_password"] = ask(
            "Please enter a password for the auth file",
            confirmation_prompt=True, hide_input=True)

    say()
    d["android"] = confirm(
        "Register an Android profile using a short code in your browser?\n"
        "Choose no for an iPhone profile or a pre-Amazon Audible account.",
        default=True)

    d["external_login"] = False
    d["with_username"] = False
    d["audible_username"] = None
    d["audible_password"] = None

    if not d["android"]:
        say()
        d["external_login"] = confirm(
            "Do you want to login with external browser?",
            default=False)

        say()
        d["with_username"] = confirm(
            "Do you want to login with a pre-amazon Audible account?",
            default=False)

    if not d["external_login"] and not d["android"]:
        d["audible_username"] = ask("Please enter your amazon username")
        d["audible_password"] = ask(
            "Please enter your amazon password",
            hide_input=True, confirmation_prompt=True
        )

    return d


@click.command("quickstart")
@pass_session
def cli(session):
    """Create a config file and a primary profile."""
    config_file: pathlib.Path = session.app_dir / CONFIG_FILE
    config = ConfigFile(config_file, file_exists=False)
    if config_file.is_file():
        m = f"Config file {config_file} already exists. Quickstart will " \
            f"not overwrite existing files."
        logger.error(m)
        raise click.Abort()

    d = ask_user(config)

    say()
    say(tabulate_summary(d))
    confirm("Do you want to continue?", abort=True)

    def register(filename):
        build_auth_file(
            filename=filename,
            username=d.get("audible_username"),
            password=d.get("audible_password"),
            country_code=d.get("country_code"),
            file_password=d.get("auth_file_password"),
            external_login=d.get("external_login"),
            with_username=d.get("with_username"),
            android=d.get("android", False)
        )

    config.add_profile(
        name=d.get("profile_name"),
        auth_file=d.get("auth_file"),
        country_code=d.get("country_code"),
        is_primary=True,
        create_auth_file=None if d.get("use_existing_auth_file") else register,
    )
