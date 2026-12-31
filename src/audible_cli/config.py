import copy
import logging
import os
import pathlib
from collections.abc import Callable
from typing import Any

import audible
import click
import toml
from audible import AsyncClient, Authenticator
from audible.exceptions import FileEncryptionError

from . import __version__
from ._dialog import ask, say
from .constants import (
    CONFIG_DIR_ENV,
    CONFIG_FILE,
    DEFAULT_CONFIG_DATA,
    PLUGIN_DIR_ENV,
    PLUGIN_PATH,
)
from .exceptions import AudibleCliException, ProfileAlreadyExists
from .utils import staged_file


logger = logging.getLogger("audible_cli.config")


class ConfigFile:
    """Presents an audible-cli configuration file.

    Instantiate a :class:`~audible_cli.config.ConfigFile` will load the file
    content by default. To create a new config file, the ``file_exists``
    argument must be set to ``False``.

    Audible-cli configuration files are written in the toml markup language.
    It has a main section named `APP` and sections for each profile named
    `profile.<profile_name>`.

    Args:
        filename: The file path to the config file
        file_exists: If ``True``, the file must exist and the file content
            is loaded.
    """

    def __init__(
            self,
            filename: str | pathlib.Path,
            file_exists: bool = True
    ) -> None:
        filename = pathlib.Path(filename).resolve()
        # Deep copy: the defaults hold nested dicts ("APP", "profile"), and a
        # shallow copy would let every ConfigFile built afterwards in the same
        # process see the profiles added to an earlier one.
        config_data = copy.deepcopy(DEFAULT_CONFIG_DATA)
        file_data = {}
        self._saved_text: str | None = None

        if file_exists:
            if not filename.is_file():
                raise AudibleCliException(
                    f"Config file {click.format_filename(filename)} "
                    f"does not exists"
                )
            self._saved_text = filename.read_text(encoding="utf-8")
            file_data = toml.loads(self._saved_text)
            logger.debug(
                "Config loaded from %s",
                click.format_filename(filename, shorten=True)
            )

        config_data.update(file_data)

        self._config_file = filename
        self._config_data = config_data

    @property
    def filename(self) -> pathlib.Path:
        """Returns the path to the config file."""
        return self._config_file

    @property
    def dirname(self) -> pathlib.Path:
        """Returns the path to the config file directory."""
        return self.filename.parent

    @property
    def data(self) -> dict[str, str | dict]:
        """Returns the configuration data."""
        return self._config_data

    @property
    def app_config(self) -> dict[str, str]:
        """Returns the configuration data for the APP section."""
        return self.data["APP"]

    def has_profile(self, name: str) -> bool:
        """Check if a profile with this name are in the configuration data.

        Args:
            name: The name of the profile
        """
        return name in self.data["profile"]

    def get_profile(self, name: str) -> dict[str, str]:
        """Returns the configuration data for these profile name.

        Args:
            name: The name of the profile
        """
        if not self.has_profile(name):
            raise AudibleCliException(f"Profile {name} does not exists")
        return self.data["profile"][name]

    @property
    def primary_profile(self) -> str:
        if "primary_profile" not in self.app_config:
            raise AudibleCliException("No primary profile set in config")
        return self.app_config["primary_profile"]

    def get_profile_option(
            self,
            profile: str,
            option: str,
            default: str | None = None
    ) -> str:
        """Returns the value for an option for the given profile.

        Looks first, if an option is in the ``profile`` section. If not, it
        searches for the option in the ``APP`` section. If not found, it
        returns the ``default``.

        Args:
            profile: The name of the profile
            option: The name of the option to search for
            default: The default value to return, if the option is not found
        """
        profile = self.get_profile(profile)
        if option in profile:
            return profile[option]
        if option in self.app_config:
            return self.app_config[option]
        return default

    def add_profile(
            self,
            name: str,
            auth_file: str | pathlib.Path,
            country_code: str,
            is_primary: bool = False,
            write_config: bool = True,
            *,
            create_auth_file: Callable[[pathlib.Path], None] | None = None,
            **additional_options
    ) -> None:
        """Adds a new profile to the config.

        Args:
            name: The name of the profile
            auth_file: The name of the auth_file
            country_code: The country code of the marketplace to use with
                this profile
            is_primary: If ``True``, this profile is set as primary in the
                ``APP`` section
            write_config: If ``True``, save the config to file
            create_auth_file: Create a new auth file after checking the profile
                name. Omit this when reusing an existing registration.
            **additional_options: Further key-value pairs stored verbatim in
                the profile section
        """
        if self.has_profile(name):
            raise ProfileAlreadyExists(name)

        auth_path = self.dirname / auth_file
        if auth_path.resolve() == self.filename:
            raise AudibleCliException("The config file cannot be an auth file.")
        created = None
        if create_auth_file is not None:
            if auth_path.exists() or auth_path.is_symlink():
                raise AudibleCliException(f"{auth_path.name} already exists.")
            create_auth_file(auth_path)
            created = auth_path.lstat()

        profile_data = {
            "auth_file": str(auth_file),
            "country_code": country_code,
            **additional_options
        }
        self.data["profile"][name] = profile_data

        previous_primary = self.app_config.get("primary_profile")
        if is_primary:
            self.app_config["primary_profile"] = name

        try:
            if write_config:
                self.write_config()
        except BaseException:
            # A profile and the file created for it belong together. Never
            # remove an existing file that other profiles may still use.
            del self.data["profile"][name]
            if is_primary:
                if previous_primary is None:
                    self.app_config.pop("primary_profile", None)
                else:
                    self.app_config["primary_profile"] = previous_primary
            if (created is not None and auth_path.exists()
                    and auth_path.lstat() == created):
                auth_path.unlink(missing_ok=True)
            raise

        logger.info("Profile %s added to config", name)

    def delete_profile(self, name: str, write_config: bool = True) -> None:
        """Deletes a profile from config.

        Args:
            name: The name of the profile
            write_config: If ``True``, save the config to file

        Note:
            Does not delete the auth file.
        """
        if not self.has_profile(name):
            raise AudibleCliException(f"Profile {name} does not exists")

        del self.data["profile"][name]

        logger.info("Profile %s removed from config", name)

        if write_config:
            self.write_config()

    def write_config(
            self,
            filename: str | pathlib.Path | None = None
    ) -> None:
        """Write the config data to file.

        Args:
            filename: If not ``None`` the config is written to these file path
                instead of ``self.filename``
        """
        f = pathlib.Path(filename or self.filename).resolve()

        text = toml.dumps(self.data)
        replace = f.exists()
        if f == self.filename:
            replace = self._saved_text is not None
        try:
            with staged_file(f, replace=replace) as written:
                written.write_text(text, encoding="utf-8")
                # A browser login can take minutes. Keep any edits made in
                # another terminal while the login was in progress.
                if f == self.filename and replace and (
                        f.read_text(encoding="utf-8") != self._saved_text):
                    raise AudibleCliException(
                        "The config changed. Run the command again."
                    )
        except OSError as error:
            raise AudibleCliException(
                f"Could not write {f.name}: {error}"
            ) from error
        if f == self.filename:
            self._saved_text = text

        click_f = click.format_filename(f, shorten=True)
        logger.info("Config written to %s", click_f)


class Session:
    """Holds the settings for the current session."""
    def __init__(self) -> None:
        self._auths: dict[str, Authenticator] = {}
        self._config: ConfigFile | None = None
        self._params: dict[str, Any] = {}
        self._app_dir: pathlib.Path = get_app_dir()
        self._plugin_dir: pathlib.Path = get_plugin_dir()

        logger.debug("Audible-cli version: %s", __version__)
        logger.debug("App dir: %s", click.format_filename(self.app_dir))
        logger.debug("Plugin dir: %s", click.format_filename(self.plugin_dir))

    @property
    def params(self):
        """Returns the parameter of the session.

        Parameter are usually added using the ``add_param_to_session``
        callback on a click option. This way an option from a parent command
        can be accessed from his subcommands.
        """
        return self._params

    @property
    def app_dir(self):
        """Returns the path of the app dir."""
        return self._app_dir

    @property
    def plugin_dir(self):
        """Returns the path of the plugin dir."""
        return self._plugin_dir

    @property
    def config(self):
        """Returns the ConfigFile for this session."""
        if self._config is None:
            conf_file = self.app_dir / CONFIG_FILE
            self._config = ConfigFile(conf_file)

        return self._config

    @property
    def selected_profile(self):
        """Returns the selected config profile name for this session.

        The `profile` to use must be set using the ``add_param_to_session``
        callback of a click option. Otherwise, the primary profile from the
        config is used.
        """
        profile = self.params.get("profile") or self.config.primary_profile
        if profile is None:
            message = (
                "No profile provided and primary profile not set "
                "properly in config."
            )
            raise AudibleCliException(message)
        return profile

    def get_auth_for_profile(
            self,
            profile: str,
            password: str | None = None
    ) -> audible.Authenticator:
        """Returns an Authenticator for a profile.

        If an Authenticator for this profile is already loaded, it will
        return the Authenticator without reloading it. This way a session can
        hold multiple Authenticators for different profiles. Commands can use
        this to make API requests for more than one profile.

        Args:
            profile: The name of the profile
            password: The password of the auth file
        """
        if profile in self._auths:
            return self._auths[profile]

        if not self.config.has_profile(profile):
            message = "Provided profile not found in config."
            raise AudibleCliException(message)

        auth_file = self.config.get_profile_option(profile, "auth_file")
        country_code = self.config.get_profile_option(profile, "country_code")

        while True:
            try:
                auth = Authenticator.from_file(
                    filename=self.config.dirname / auth_file,
                    password=password,
                    locale=country_code)
                break
            except (FileEncryptionError, ValueError):
                say("Auth file is encrypted but no/wrong password is provided")
                password = ask(
                    "Please enter the auth-file password (or enter to exit)",
                    hide_input=True,
                    default="")
                if len(password) == 0:
                    # Leaving the prompt empty is how the user asks to stop,
                    # so the decryption error is not what caused the abort
                    raise click.Abort() from None

        click_f = click.format_filename(auth_file, shorten=True)
        logger.debug("Auth file %s for profile %s loaded.", click_f, profile)

        self._auths[profile] = auth
        return auth

    @property
    def auth(self):
        """Returns the Authenticator for the selected profile."""
        profile = self.selected_profile
        password = self.params.get("password")
        return self.get_auth_for_profile(profile, password)

    def get_client_for_profile(
            self,
            profile: str,
            password: str | None = None,
            **kwargs
    ) -> AsyncClient:
        auth = self.get_auth_for_profile(profile, password)
        kwargs.setdefault("timeout", self.params.get("timeout", 5))
        return AsyncClient(auth=auth, **kwargs)

    def get_client(self, **kwargs) -> AsyncClient:
        profile = self.selected_profile
        password = self.params.get("password")
        return self.get_client_for_profile(profile, password, **kwargs)


def get_app_dir() -> pathlib.Path:
    app_dir = os.getenv(CONFIG_DIR_ENV) or click.get_app_dir(
        "Audible", roaming=False, force_posix=True
    )
    return pathlib.Path(app_dir).resolve()


def get_plugin_dir() -> pathlib.Path:
    plugin_dir = os.getenv(PLUGIN_DIR_ENV) or (get_app_dir() / PLUGIN_PATH)
    return pathlib.Path(plugin_dir).resolve()
