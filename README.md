<h1 align="center">WaybackPro</h1>
<p align="center">Recover Twitter/X posts and media from the Wayback Machine and browse them offline.</p>
<p align="center"><strong>English</strong> | <a href="README.es.md">Español</a></p>
<p align="center">
  <a href="https://pypi.org/project/waybackpro/"><img src="https://img.shields.io/pypi/v/waybackpro?style=flat&amp;color=2563a8" alt="PyPI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.9%2B-2563a8?style=flat" alt="Python 3.9+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-475569?style=flat" alt="License: MIT"></a>
  <a href="https://github.com/Hydza/WaybackPro/actions/workflows/tests.yml"><img src="https://img.shields.io/github/actions/workflow/status/Hydza/WaybackPro/tests.yml?branch=main&amp;label=tests&amp;style=flat" alt="Tests"></a>
</p>

![Offline gallery showing a tweet, its photos, full-text search and a year filter](docs/img/gallery-tweets-en.jpg)

## Features

- **Find archived posts.** Search the Wayback Machine’s CDX index by handle and date range, fall back to TimeMap and check saved profiles and timelines. Start with a single tweet or a file of links.
- **Follow account changes.** Match historical handles by author ID and trace reposts back to the original post for missing attachments.
- **Recover media.** Try alternate captures and resolutions for photos, videos and GIFs. Include avatars, banners and thumbnails, or skip Twitter’s live media servers.
- **Resume interrupted downloads.** Each project keeps its queue and progress in SQLite. Retry incomplete searches, check file sizes and verify SHA-256 hashes.
- **Use existing files.** Import HTML, JSON and media, rescan captures offline, reuse files from other projects and open older `proyecto.db` projects.
- **Browse and export.** Search the offline HTML gallery, filter by year, account or media type, and switch between posts and a grid. Export CSV, JSON and capture links. The CLI, menu and gallery support English and Spanish.

## Installation

Requires [Python 3.9+](https://www.python.org/downloads/). No third-party runtime dependencies.

### PyPI (recommended)

```sh
pip install waybackpro
```

For an isolated installation, choose `pipx install waybackpro` or `uv tool install waybackpro`.

### Portable ZIP

Download `WaybackPro-<version>.zip` from [GitHub Releases](https://github.com/Hydza/WaybackPro/releases/latest) and extract it.

- **Windows** — Double-click `WAYBACK.bat`.
- **Linux or macOS** — Open the extracted folder in a terminal and run `sh wayback.sh`.

Both launchers open the menu. To run a command without installing, replace `waybackpro` with `python wayback.py` in the examples.

### From source

```sh
git clone https://github.com/Hydza/WaybackPro.git
cd WaybackPro
pip install .
```

To run directly from the checkout, skip the install step and use `python wayback.py`.

## Quick Start

Replace `ACCOUNT` with the handle, without the `@`. The gallery opens when the download finishes.

```sh
waybackpro all -u ACCOUNT --open
```

Press Ctrl+C to stop. Repeat the same command to resume. To narrow a search or process only the links in a text file, try one of these commands.

```sh
waybackpro all -u ACCOUNT --from 2019 --to 2021 -p history
waybackpro all -l links.txt --list-only -p selected
```

A single account defaults to `archives/ACCOUNT/`. Keep `gallery.html` beside `media/` when copying the gallery. The same folder contains `tweets.csv`, `tweets.json`, `capture_links.txt` and a report of unrecovered items in `missing.txt`.

### Commands

Run `waybackpro` for the interactive menu. In the table, `NAME` is the project folder name.

| Command | Purpose |
| --- | --- |
| `waybackpro all -u ACCOUNT --open` | Search, download and open the gallery. |
| `waybackpro search -u ACCOUNT` | Index captures without downloading posts. |
| `waybackpro tweets -p NAME` | Download pending posts. |
| `waybackpro media -p NAME` | Download pending media. |
| `waybackpro add ./backup -p NAME` | Import local files or folders. |
| `waybackpro reuse ./archives/other -p NAME` | Copy matching media from another project offline. |
| `waybackpro retry -p NAME` | Resume searches and retry failed downloads. |
| `waybackpro reanalyze -p NAME` | Scan saved captures offline for more media. |
| `waybackpro verify -p NAME` | Check for missing files and size changes. |
| `waybackpro gallery -p NAME --open` | Rebuild exports and open the gallery. |
| `waybackpro status -p NAME` | Show project progress. |
| `waybackpro projects` | List saved projects. |

## Advanced options

Place options after the command, as in `waybackpro retry -p NAME --index-only`.

<details>
<summary>Project, language and help</summary>

| Flag | Purpose |
| --- | --- |
| `-p`, `--project`, `--proyecto` | Name the project. Defaults to the handle for one account. |
| `--folder`, `--carpeta` | Set the parent directory for projects. |
| `--lang`, `--idioma` | Use `en` or `es` for messages and the gallery. |
| `--open`, `--abrir` | Open the gallery in the browser when done. |
| `-v`, `--verbose` | Show more detail. |
| `-h`, `--help` | Show global or command help, e.g. `waybackpro all --help`. |
| `--version` | Print the installed version with `waybackpro --version`. |

</details>

<details>
<summary>Search and capture selection</summary>

| Flag | Purpose |
| --- | --- |
| `-u`, `--user`, `--usuario` | Handles, profiles or tweet URLs for `all` or `search`. Repeatable. Required for `search`. |
| `-l`, `--links` | Read a text file of links with `all`. Repeat for multiple files. |
| `--list-only`, `--solo-lista` | Skip account searches for users found in link files. |
| `--from`, `--desde` | Start year or date for `all` and `search`, e.g. `2019` or `20190601`. |
| `--to`, `--hasta` | End year or date for `all` and `search`. |
| `--no-aliases`, `--sin-alias` | Skip historical handle checks. |
| `--no-profiles`, `--sin-perfiles` | Skip archived profiles and timelines. |
| `--max-pages`, `--max-paginas` | Profile pages per account. Default 600. Use 0 to skip. |
| `--max-captures`, `--max-capturas` | Captures to try per tweet. Default 4. |

</details>

<details>
<summary>Media, retries and verification</summary>

| Flag | Purpose |
| --- | --- |
| `--no-cdn`, `--sin-cdn` | Skip Twitter’s live media servers. By default, WaybackPro also tries them. |
| `--no-syndication`, `--sin-syndication` | Disable the Twitter syndication fallback. |
| `--profile-images`, `--perfil` | Include profile pictures and banners. |
| `--no-thumbnails`, `--sin-miniaturas` | Skip video thumbnails. |
| `--force`, `--forzar` | Retry items marked missing or empty. |
| `--index-only`, `--solo-indice` | With `retry`, resume searches without processing downloads. |
| `--hash` | With `verify`, compare media against saved SHA-256 hashes. |

</details>

<details>
<summary>Network, proxies and limits</summary>

| Flag | Purpose |
| --- | --- |
| `--threads`, `--hilos` | Parallel downloads sharing the rate limit. Default 4. |
| `--rps` | Wayback requests per second. Default 1. |
| `--rps-cdx` | CDX requests per second. Default 0.35. |
| `--timeout` | Response timeout in seconds. Defaults to 45, or 150 for index requests. |
| `--retries`, `--reintentos` | Retries per request after network errors. Default 4. |
| `--limit`, `--limite` | Limit items processed. Default 0 means unlimited. |
| `--max-requests`, `--max-peticiones` | Cap HTTP requests across workers, including retries and redirects. |
| `--proxy` | Add a proxy URL. Repeatable. |
| `--proxies` | Read one proxy per line from a file. |
| `--insecure`, `--inseguro` | Disable TLS certificate verification. |

</details>

<details>
<summary>Configuration, aliases and older projects</summary>

- `WAYBACK_DIR` sets the parent directory for projects. The installed CLI defaults to `archives/` in the current directory. The portable version uses `archives/` next to `wayback.py`.
- `WAYBACK_LANG` sets the default language (`en` or `es`). Otherwise the CLI detects the system language.
- `WAYBACK_PROXY` accepts a comma-separated list of proxies.

A handle is a shortcut for `all -u`. Spanish command names work in either language. For an older project, point `--folder` at its parent directory. Opening it migrates `proyecto.db` to `project.db` if the new file does not exist.

```sh
waybackpro @ACCOUNT
waybackpro todo -u ACCOUNT --abrir
waybackpro status -p NAME --folder ./backup
```

</details>

[MIT license](LICENSE) · [Font license](waybackpro/assets/OFL.txt) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

*The demo account and tweets are fictional. Images courtesy of NASA, ESA/Samantha Cristoforetti, NASA/JPL and the Space Science Institute.*
