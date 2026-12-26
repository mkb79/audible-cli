<p align="center">
  <img src="assets/banner-1536x384.png" alt="audible-cli" style="max-width: 768; width: 100%; height: auto;">
</p>

<h1 align="center" style="font-size: 2em; font-weight: 600; margin-bottom: 0.5em;">
  <strong>AUDIBLE-CLI</strong>
</h1>

<p align="center">
  <b>A powerful command-line tool for managing and downloading your Audible audiobooks.</b><br>
  Built with ❤️ in Python.
</p>

<p align="center">
  <a href="https://pypi.org/project/audible-cli/"><img src="https://img.shields.io/pypi/v/audible-cli?color=blue&logo=pypi"></a>
  <a href="https://pypi.org/project/audible-cli/"><img src="https://img.shields.io/pypi/pyversions/audible-cli?logo=python&logoColor=yellow"></a>
  <a href="https://pypi.org/project/audible-cli/"><img src="https://img.shields.io/pypi/dm/audible-cli"></a>
  <a href="https://github.com/mkb79/audible-cli/releases"><img src="https://img.shields.io/github/v/release/mkb79/audible-cli?logo=github"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/mkb79/audible-cli"></a>
</p>

> [!NOTE]
> ### 🦀 audible-rs — a Rust rewrite in the making, experienced testers wanted
>
> A ground-up **Rust** reimplementation of `audible-cli` (and the
> [`Audible`](https://github.com/mkb79/Audible) library) is in active
> development: one fast, statically-linked binary — **no Python required** —
> with a reworked command set, an encrypted auth format, a local library
> database (SQLite/FTS5), and a capability-based plugin system.
>
> It is **pre-alpha** and I'm looking for **experienced users** to run it
> against real accounts and report the rough edges. If you're comfortable on
> the command line and don't mind occasional breakage, please help kick the
> tyres → **[github.com/mkb79/audible-rs](https://github.com/mkb79/audible-rs)**
> (the README there has a one-line installer for prebuilt Linux/macOS binaries).
> Share feedback, questions and findings in the
> **[audible-rs Discussions](https://github.com/mkb79/audible-rs/discussions)**.
>
> `audible-cli` stays fully supported — audible-rs is the future direction,
> not an immediate replacement, and the two use separate config directories,
> so you can run them side by side.

---

## ✨ Features

- 🔑 Manage multiple Audible accounts (profiles)
- 📚 Browse and export your **library** and **wishlist**
- 🎧 Download audiobooks in **AAXC** or **AAX** with metadata & chapters
- ⚡ Fast HTTP requests powered by [httpx](https://www.python-httpx.org/)
- 🛠️ Plugin system for custom commands & extensions
- 💻 Cross-platform: Linux, macOS, Windows
- 🚀 Prebuilt executables (no Python required)

---

## 📦 Installation

**With [uv tool](https://docs.astral.sh/uv/guides/tools/#installing-tools) (recommended)**

```shell
uv tool install audible-cli
```

**With [uvx](https://docs.astral.sh/uv/guides/tools/#running-tools)**

```shell
uvx --from audible-cli audible
```

**From PyPI**

```shell
pip install audible-cli
```

**From GitHub**

```shell
git clone https://github.com/mkb79/audible-cli.git
cd audible-cli
pip install .
```

**⚡ Faster crypto (optional)**

Install the optional `cryptography` extra to enable audible's Rust-accelerated
crypto backend. It noticeably speeds up cryptographic operations such as fetching
activation bytes and decrypting AAX/AAXC files:

```shell
pip install "audible-cli[cryptography]"
# or, when installed as a tool:
uv tool install "audible-cli[cryptography]"
```

Without the extra, audible-cli still works using the pure-Python fallback.

---

## 🖥️ Standalone executables

Don’t want to install Python?  
Prebuilt binaries are available on the [releases page](https://github.com/mkb79/audible-cli/releases).

> ℹ️ The prebuilt binaries bundle an accelerated crypto backend, with no
> extra setup — the Rust-based `cryptography` everywhere except Windows on
> arm64, which uses `pycryptodome` because `cryptography` publishes no wheel
> for it. Either way you are not on the slow pure-Python fallback.

> ℹ️ The executables also contain the Android helper that `audible download
> --spatial` pushes to the phone, so that works from them without a JDK. When
> building one yourself, see
> [The on-device helper is built from source](#the-on-device-helper-is-built-from-source).

**Windows** — [x86_64 onedir](https://github.com/mkb79/audible-cli/releases/latest/download/audible_win_x86_64_dir.zip) (recommended), [x86_64 onefile](https://github.com/mkb79/audible-cli/releases/latest/download/audible_win_x86_64.zip)  
Also on ARM: [arm64 onedir](https://github.com/mkb79/audible-cli/releases/latest/download/audible_win_arm64_dir.zip), [arm64 onefile](https://github.com/mkb79/audible-cli/releases/latest/download/audible_win_arm64.zip)

**macOS** — Apple silicon only: [onefile](https://github.com/mkb79/audible-cli/releases/latest/download/audible_mac_arm64.zip), [onedir](https://github.com/mkb79/audible-cli/releases/latest/download/audible_mac_arm64_dir.zip)  
On an Intel Mac, install from PyPI instead: `pipx install audible-cli`

**Linux** — take these: [x86_64](https://github.com/mkb79/audible-cli/releases/latest/download/audible_linux_ubuntu_22_04_x86_64.zip), [arm64](https://github.com/mkb79/audible-cli/releases/latest/download/audible_linux_ubuntu_22_04_arm64.zip)  
Built on Ubuntu 22.04, so they need glibc 2.35 — Ubuntu 22.04, Debian 12, RHEL 9 and anything newer.  
There are also builds on a 24.04 base ([x86_64](https://github.com/mkb79/audible-cli/releases/latest/download/audible_linux_ubuntu_24_04_x86_64.zip), [arm64](https://github.com/mkb79/audible-cli/releases/latest/download/audible_linux_ubuntu_24_04_arm64.zip)). They need glibc 2.38 and so reach fewer systems; take one only if you have a reason to.

> ℹ️ The download names now carry the architecture. The old names without one
> (`audible_mac.zip`, `audible_win.zip` and the rest) are still published
> alongside and will be dropped after 15 November 2026.

⚠️ *On Windows, prefer the **onedir** build for faster startup.*

---

## 🚀 Quickstart

1. Run the interactive setup:

   ```shell
   audible quickstart
   ```

   → creates config, profile, and auth file.

2. List your library:

   ```shell
   audible library list
   ```

3. Download your entire library:

   ```shell
   audible download --all --aax
   ```

---

### Choosing a login

For a new installation, run `audible quickstart`. When you create an auth file,
the wizard offers Android device-code login by default. Choose **no** to use
an iPhone profile with a browser or terminal login. These are account
registrations. Neither login needs a connected phone.

If you already have a config file, you can add an Android profile in one step.

```shell
audible manage profile add -P android -cc us -f android.json --android
```

Open the Amazon URL printed by the CLI for your marketplace and enter the
short code there. If the file already exists, the command reuses it without
signing in again. To create only the auth file, use
`audible manage auth-file add -cc us -f android.json --android`.

For an iPhone profile, sign in with your browser, then attach the new file
to a profile.

```shell
audible manage auth-file add -cc us -f iphone.json --external-login
audible manage profile add -P iphone -cc us -f iphone.json
```

If prompted for the final browser address, paste the **full redirect URL**
into the CLI, even if the page reports an error. Keep the URL private.

Both commands that create auth files ask for an optional local encryption
password. You can leave it blank, or pass `--password ''` in a script to
explicitly create an unencrypted file. Keep auth files private. They contain
credentials that grant access to your account.

Use `--is-primary` when adding a profile to make it the default. To check
a specific profile, run `audible -P android library list` or
`audible -P iphone library list`.

---

## 📚 Common use cases

| Goal | Command |
|------|---------|
| List all audiobooks | `audible library list` |
| List titles marked as spatial audio | `audible library list --spatial` |
| Export library to JSON | `audible library export --format json --output library.json` |
| Export spatial titles to CSV | `audible library export --spatial --format csv --output spatial.csv` |
| Download a spatial audio title (decrypts on a Widevine L1 phone over adb) | `audible download --spatial --asin B0DWB2R952` |
| Add to wishlist | `audible wishlist add --asin B004V00AEG` |
| Download since date | `audible download --start-date "2023-01-01" --aaxc --all` |
| Switch profile | `audible -P germany library list` |

---

## ⚙️ Configuration & Profiles

### App directory

`audible-cli` stores its configuration files in an **app directory**.  

| OS       | Path                                      |
|----------|-------------------------------------------|
| Windows  | `C:\Users\<user>\AppData\Local\audible`   |
| Linux    | `~/.audible`                              |
| macOS    | `~/.audible`                              |

You can override this by setting the environment variable:

```shell
export AUDIBLE_CONFIG_DIR=/path/to/dir
```

---

### Config file

- Name: `config.toml`  
- Format: [TOML](https://toml.io/en/)  
- Structure:
  - `[APP]` section → global defaults  
  - `[profile.<name>]` section → settings per Audible account  

Example:

```toml
[APP]
primary_profile = "default"
filename_mode   = "ascii"
chapter_type    = "tree"

[profile.default]
auth_file    = "auth.json"
country_code = "us"

[profile.germany]
auth_file    = "auth_de.json"
country_code = "de"
```

---

### Profiles

- Each profile corresponds to an Audible account or marketplace  
- Contains:  
  - `auth_file` → authentication file  
  - `country_code` → Audible marketplace (`us`, `de`, `uk`, …)  
- Switch profiles with:  

```shell
audible -P germany library list
```

The `[APP].primary_profile` is used if no profile is specified.

---

### Auth files

- Stored in the same app directory as the config file  
- Can be password-protected:  

```shell
audible -p "mypassword" download --asin <ASIN>
```

- If no password is passed, you will be prompted with hidden input  

---

### Config options

🔧 **APP section**
- `primary_profile`: default profile if none is specified  
- `filename_mode`: filename handling for downloads  
  - `ascii` (default)  
  - override with `--filename-mode`  
- `chapter_type`: chapter format for downloads  
  - `tree` (default)  
  - override with `--chapter-type`  

👤 **Profile section**
- `auth_file`: authentication file for this profile  
- `country_code`: Audible marketplace  
- `filename_mode`: overrides `[APP].filename_mode`  
- `chapter_type`: overrides `[APP].chapter_type`  

---

## 🤖 Continuous integration (GitHub Actions)

`audible-cli` can run headless in CI, for example to export your library on a
schedule. The [`setup-audible-cli`](https://github.com/mkb79/setup-audible-cli)
action installs `audible-cli` and configures a minimal, ephemeral Audible
authentication on the runner, so later steps can run `audible` commands.

Signed Audible API requests need only two values from your local `auth.json`, so
there is no need to upload the whole config directory. If you have not
authenticated yet, do it once locally with `audible quickstart` (or
`audible manage auth-file add`); this writes an `auth.json` into your config
directory. The two values a runner needs are:

- `adp_token`
- `device_private_key` (a PEM block)

Add them as repository **secrets** and your marketplace as a plain **variable**.
With [`gh`](https://cli.github.com/) and `jq` you can read both straight from
`auth.json`:

```shell
jq -r .device_private_key auth.json | gh secret set AUDIBLE_DEVICE_PRIVATE_KEY
jq -r .adp_token          auth.json | gh secret set AUDIBLE_ADP_TOKEN
gh variable set AUDIBLE_COUNTRY_CODE --body de   # your Audible marketplace
```

Then the workflow is just:

```yaml
name: Audible export

on:
  workflow_dispatch:
  schedule:
    - cron: "0 8 * * *"

jobs:
  export:
    runs-on: ubuntu-latest
    steps:
      - uses: mkb79/setup-audible-cli@v1
        with:
          adp-token: ${{ secrets.AUDIBLE_ADP_TOKEN }}
          device-private-key: ${{ secrets.AUDIBLE_DEVICE_PRIVATE_KEY }}
          country-code: ${{ vars.AUDIBLE_COUNTRY_CODE }}

      - run: audible library export --format json --output library.json
```

Only these two values are stored as secrets; access and refresh tokens, cookies,
and account details are never uploaded, and the runner's auth files exist only
for the lifetime of the job. See the
[`setup-audible-cli`](https://github.com/mkb79/setup-audible-cli) action for its
full set of inputs and outputs.

> ⚠️ These credentials grant access to your Audible account. Run authenticated
> workflows only from trusted branches, scheduled runs, or manual dispatches,
> never from arbitrary pull-request code.

A live example: [earshot](https://github.com/DanMat/earshot) refreshes its data
from Audible on a daily schedule using this action.

---

## 🧩 Built-in commands

- **activation-bytes** → Manage DRM activation keys  
- **api** → Call raw Audible API endpoints  
- **download** → Download audiobooks  
- **library** → List, export your library  
- **wishlist** → Manage wishlist (list, add, remove, export)  
- **manage** → Profiles, configs, auth-files  
- **quickstart** → Interactive setup  

Show help:

```shell
audible <command> -h
```

---

## 🎧 Spatial audio in your library

Use `audible library list --spatial` to list titles that Audible marks as
spatial audio. The same filter works with `library export` in JSON, CSV
and TSV. You can combine it with `--start-date`, `--end-date` and
`--resolve-podcasts`.

The filter uses the audio assets in your library metadata. Titles without
a spatial label are left out. You can use any profile without connecting
a phone. A library with no matches produces an empty list.

### Downloading spatial audio

Audible delivers spatial titles (Dolby Atmos, E-AC-3 JOC) as streams whose
Widevine key only ever exists inside a Widevine L1 trusted execution
environment. `audible download --spatial` borrows one: an Android phone with
genuine L1 Widevine connected over USB (adb). The phone obtains the license and
decrypts the bitstream *without decoding it*, so the result is a lossless,
unencrypted copy of the original stream in its original container.

```shell
audible download --spatial --asin B0DWB2R952 -o ~/audiobooks
audible download --spatial --all -o ~/audiobooks       # the spatial titles in your library
audible download --spatial --asin B0DWB2R952 --device 1234567   # several phones connected
```

What the phone needs:

- genuine **Widevine L1** that the license server accepts;
- **USB debugging** enabled (nothing is installed: a small helper is pushed to
  `/data/local/tmp` and started with `app_process`; the screen may be off, no
  root needed);
- a license that does not require a secure decoder.

The same helper runs unmodified on Android 5.1 and Android 10. The first time a
phone is used from the adb shell user it performs the standard Widevine
provisioning round-trip with Google (a few seconds). `--spatial` combines with
`--cover`, `--chapter` and the other additional content; a selected title
without a spatial rendition is skipped with a warning, not treated as a
failure. Output files:

| File | Content |
|---|---|
| `<title>.mp4` | unencrypted MP4 holding the E-AC-3 JOC stream, original structure and timing |
| `<title>.spatial.json` | metadata, chapters and a checksum of the stream |

The transfer dominates: a 54-minute title takes about 9 minutes over a slow
link to the phone, roughly 4 of them moving the stream to and from it.

### The on-device helper is built from source

The helper (`src/audible_cli/_l1/java`) is not stored as a compiled jar in git.
It is compiled when needed:

- **Packages.** Building an sdist or a wheel compiles it and ships
  `audible-l1.jar` inside the package, so installing a release needs no build
  tools. The standalone executables include it too.
- **A checkout.** With an editable install the jar is built the first time a
  `--spatial` download runs, and whenever the source has changed since.
- **By hand.** `python -m audible_cli._l1.build_jar` (`--check` reports whether it
  is up to date). Run this before PyInstaller builds a standalone executable,
  and pass `--collect-data audible_cli` so the jar goes in.

Building needs a JDK (`javac`) and a DEX compiler: the Android SDK's `d8`
(build-tools) or legacy `dx` if installed, otherwise R8 is downloaded once from
Google Maven (set `AUDIBLE_L1_NO_DOWNLOAD=1` to forbid that, or `D8`/`R8_JAR` to
point at a copy). The Android platform jar is not required; the helper compiles
against the compile-time stand-ins in `src/audible_cli/_l1/stubs`. To build a
package without a JDK, set `AUDIBLE_L1_SKIP_JAR=1`; `--spatial` then needs a
JDK at run time.

---

## 🔧 Plugins & Extensions

### Custom plugin commands

Create a file in the plugin folder, e.g. `cmd_hello.py`:

```python
import click

@click.command(name="hello")
def cli():
    click.echo("Hello from plugin!")
```

> **Important:** A **custom plugin must start with the prefix `cmd_`**. The loader scans for `cmd_*.py` files and attaches each command to the CLI.

Run:

```shell
audible hello
```

### Plugin packages

You can also distribute plugins as Python packages via entry points.  
The entry point group is **`audible.cli_plugins`**.

#### Example: pyproject.toml

```toml
[project]
name = "audible-myplugin"
version = "0.1.0"
dependencies = ["audible-cli", "click"]

[project.entry-points."audible.cli_plugins"]
my_command = "myplugin.cli:my_command"
another    = "myplugin.cli:another"
```

After installation, your plugin commands will automatically be available in `audible`:

```shell
audible my-command
audible another
```

---

## 🔊 Verbosity

Control logging output:

```shell
audible -v debug library list
audible -v error download --all
```

Levels: `debug`, `info`, `warning`, `error`, `critical`  
Default: `info`

---

## 🔀 Output and diagnostics

Every command keeps its two streams apart. **stdout** carries the result you
asked for: an API response, a list of titles, the activation bytes. **stderr**
carries everything else — progress, warnings, errors, and the questions an
interactive command asks. So a pipe only ever receives the payload:

```shell
audible api library | jq '.items[].title'
audible library list > titles.txt
```

To keep a record of a run, use `--log-file` rather than redirecting a stream.
It writes the same log with a timestamp, module and line, follows `--verbosity`,
and appends across runs:

```shell
audible --log-file audible.log download --all
```

Colour follows the terminal, and honours `NO_COLOR` and `FORCE_COLOR`.

Questions go to stderr too, so `2>` on an interactive command hides the
question while the command waits for an answer. Keep that stream on screen
while answering. `--log-file` is no substitute there: it records what the
command has to say about its work, not the conversation, and deliberately
so — a password or a captcha answer has no business in a file on disk.

---

## 📊 Progress display

`download` reserves the bottom rows of the terminal for one progress line per job
plus one for the queue. Log output scrolls above them and stays in the scrollback
when the command finishes.

Resizing the window during a download can leave a copy of the old lines standing
above the new ones until the next log line scrolls them away. A program cannot see
what the terminal did with rows it has already drawn, so this is a limit shared by
every tool that pins progress without taking the whole screen. Pass `--no-progress`
to turn the display off.

---

## 🧩 Add-ons

- [audible-cli-flask](https://github.com/mkb79/audible-cli-flask) → Run `audible-cli` in a Flask web server  
- [audible-series](https://pypi.org/project/audible-series/) → Organize series from your library  

Want your add-on listed? → Open a PR or issue 🚀

---

## 🤝 Contributing

Contributions welcome!  
- File [issues](https://github.com/mkb79/audible-cli/issues)  
- Open pull requests  
- Share plugins and add-ons  

---

## License

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0-only)**.  
See [LICENSE](./LICENSE) for details.