# WaybackPro

Recover Twitter/X posts and media from the Wayback Machine for offline browsing.

**English** | [Español](README.es.md)

[![PyPI](https://img.shields.io/pypi/v/waybackpro?style=flat&color=2563a8)](https://pypi.org/project/waybackpro/)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-2563a8?style=flat)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-475569?style=flat)](LICENSE)
[![Tests](https://img.shields.io/github/actions/workflow/status/Hydza/WaybackPro/tests.yml?branch=main&label=tests&style=flat)](https://github.com/Hydza/WaybackPro/actions/workflows/tests.yml)

![Offline gallery with tweet search, a year filter and photos](docs/img/gallery-tweets-en.jpg)

## Quick Start

Replace `ACCOUNT` with a Twitter/X handle, without the `@`.

```sh
pip install waybackpro
waybackpro all -u ACCOUNT --open
```

The gallery opens when the download finishes. Press Ctrl+C to stop early and repeat the command to resume.

## Commands

| Command | What it does |
| --- | --- |
| `waybackpro` | Open the interactive menu. |
| `waybackpro search -u ACCOUNT` | Find captures without downloading the posts. |
| `waybackpro all -l links.txt --list-only` | Process a list of links without expanding the search to entire accounts. |
| `waybackpro projects` | List saved projects. |
| `waybackpro status -p ACCOUNT` | Show progress and missing files. |
| `waybackpro retry -p ACCOUNT` | Resume incomplete searches and retry failed downloads. |
| `waybackpro verify -p ACCOUNT --hash` | Check saved media against its SHA-256 hashes. |
| `waybackpro gallery -p ACCOUNT --open` | Rebuild the exports and open the gallery. |

The project folder `archives/ACCOUNT/` contains `gallery.html`, `tweets.csv`, `tweets.json` and a report of missing items in `missing.txt`. Keep `gallery.html` and `media/` together when copying the gallery.

<details>
<summary>Run from a ZIP or source checkout</summary>

Extract the [release ZIP](https://github.com/Hydza/WaybackPro/releases/latest) or [clone the repository](https://github.com/Hydza/WaybackPro). From the project folder, replace `waybackpro` with `python wayback.py` in any command.

```sh
python wayback.py all -u ACCOUNT --open
```

For the interactive menu, double-click `WAYBACK.bat` on Windows or run `sh wayback.sh` on macOS or Linux.

</details>

<details>
<summary>Date ranges, media sources and request limits</summary>

```sh
waybackpro all -u ACCOUNT --from 2019 --to 2021 --no-cdn
waybackpro all --help
```

- `--from` and `--to` accept years or dates in `YYYYMMDD` format.
- `--no-cdn` skips Twitter’s live media servers and uses archived copies only.
- `--max-requests 500` caps HTTP requests for this run, including retries and redirects.

</details>

<details>
<summary>Project folders and language</summary>

Use `-p NAME` to name a project and `--folder PATH` to choose where projects are stored. Set `WAYBACK_DIR` to change the default folder.

```sh
waybackpro all -u ACCOUNT -p research --folder ./data --lang en
waybackpro status -p research --folder ./data
```

Use `--lang en` or `--lang es` to set the language of the CLI and gallery.

</details>

---

[Font license](waybackpro/assets/OFL.txt) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

*Demo account and posts are fictional. Images courtesy of NASA, ESA/Samantha Cristoforetti, NASA/JPL and the Space Science Institute.*
