# WaybackPro

[Español](README.es.md)

WaybackPro searches the Wayback Machine for tweets from a Twitter/X account.
It saves the text and any photos, videos or GIFs it can recover, then builds
a gallery you can browse offline. Gaps in the archive show up in `missing.txt`.

![Offline gallery with search and a year filter](docs/img/gallery-tweets-en.jpg)

The example account and tweets are fictional. Images courtesy of NASA,
ESA/Samantha Cristoforetti, NASA/JPL and the Space Science Institute.

## Install from PyPI

WaybackPro requires [Python 3.9 or later](https://www.python.org/downloads/).

```sh
pip install waybackpro
waybackpro
```

Run `waybackpro` without arguments to open the interactive menu.

## Recover an account

Replace `ACCOUNT` with the handle, without the @ sign.

```sh
waybackpro all -u ACCOUNT --open
```

WaybackPro saves progress in `archives/ACCOUNT/`. Press Ctrl+C to stop and
repeat the command to resume. Add `--no-cdn` to use only archived copies of
media. By default, WaybackPro also checks Twitter's live media servers.

```sh
waybackpro status -p ACCOUNT
waybackpro retry -p ACCOUNT
waybackpro gallery -p ACCOUNT --open
waybackpro all --help
```

Keep `gallery.html` and `media/` together when copying the gallery. The same
project folder contains `tweets.csv` and `tweets.json`.

## Run from a ZIP or source checkout

Extract the [release ZIP](https://github.com/Hydza/WaybackPro/releases/latest)
or [clone the repository](https://github.com/Hydza/WaybackPro).
From the project folder, use `python wayback.py`
in place of `waybackpro`. You can also double-click `WAYBACK.bat` on Windows
or run `sh wayback.sh` on macOS and Linux.

[MIT license](LICENSE) · [Font license](waybackpro/assets/OFL.txt) · [Security](SECURITY.md)
