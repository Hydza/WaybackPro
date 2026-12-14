from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import webbrowser
from contextlib import closing
from pathlib import Path

from . import __version__
from .config import Config, is_project, proxies_from_env
from .export import write_all
from .extract import normalize_links, parse_status, parse_wayback, ts_from_url, urls_in_text
from .i18n import LANGUAGE_SWITCH, LANGS, detect, get_lang, join_messages, set_lang, t, translate_argparse
from .net import RequestLimit, Stopped
from .pipeline import Archiver
from .reuse import reuse_media
from .ui import Clock, UI, fmt_duration

ROOT = Path(__file__).resolve().parent.parent
FROM_SOURCE = (ROOT / "wayback.py").exists()
DEFAULT_BASE = Path(os.environ.get("WAYBACK_DIR") or (ROOT if FROM_SOURCE else Path.cwd()) / "archives")
IMPORT_DEFAULT = ROOT.parent if FROM_SOURCE else Path.cwd()

COMMANDS = {"all": "todo", "search": "buscar", "add": "agregar", "reuse": "reutilizar", "tweets": None, "media": "medios",
            "retry": "reintentar", "reanalyze": "reanalizar", "verify": "verificar", "gallery": "galeria",
            "status": "estado", "projects": "proyectos"}
ALIAS_TO_CMD = {alias: cmd for cmd, alias in COMMANDS.items() if alias}

EXAMPLES_EN = r"""
  python wayback.py                              (interactive menu)
  python wayback.py @someone                     shortcut for all -u @someone
  python wayback.py all -u someone               search for archived posts from @someone and download available files
  python wayback.py all -u old_name -u new_name -p my_project
  python wayback.py all -l wayback_links.txt     use your own list of links
  python wayback.py add ./backup -p my_project   import links, captures and media from a folder
  python wayback.py retry -p my_project          retry failed downloads and incomplete searches
  python wayback.py gallery -p my_project --open build and open the gallery
  python wayback.py status -p my_project
  python wayback.py verify -p my_project         check for missing files and changes in media size
  python wayback.py verify -p my_project --hash  also compare media files with their saved SHA-256 hashes

Spanish aliases such as todo, buscar and verificar work in either language.

Proxies (optional): --proxy http://user:pass@host:port  |  --proxies list.txt (host:port:user:pass)
                    or the WAYBACK_PROXY environment variable.
Press Ctrl+C to stop. Repeat the command to resume.
"""


def sanitize(name: str) -> str:
    name = re.sub(r"[^\w.-]+", "_", name.strip().lstrip("@")).strip(".") or "project"
    if re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[0-9¹²³]", name.split(".")[0], re.I):
        name = "project-" + name
    # Leave room for nested media paths and avoid collisions between long alias lists.
    encoded = name.encode()
    if len(encoded) > 120:
        digest = hashlib.sha256(encoded).hexdigest()[:12]
        name = encoded[:107].decode(errors="ignore") + "-" + digest
    return name


def list_projects(base: Path) -> list[str]:
    if not base.exists():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and is_project(p))


def _number(kind, *, allow_zero=False):
    def parse_number(value):
        try:
            number = kind(value)
        except ValueError:
            raise argparse.ArgumentTypeError(t("'{value}' is not a valid number", value=value)) from None
        if allow_zero and number < 0:
            raise argparse.ArgumentTypeError(t("must be 0 or greater (got {value})", value=value))
        if not allow_zero and number <= 0:
            raise argparse.ArgumentTypeError(t("must be greater than 0 (got {value})", value=value))
        return number

    return parse_number


def build_parser() -> argparse.ArgumentParser:
    translate_argparse()
    common = argparse.ArgumentParser(add_help=False)
    add = common.add_argument_group(t("general options")).add_argument
    count = _number(int, allow_zero=True)
    add("-p", "--project", "--proyecto", help=t("project name (subfolder of the projects directory)"))
    add("--folder", "--carpeta", type=Path, default=DEFAULT_BASE,
        help=t("folder where projects are stored (default: {path})", path=DEFAULT_BASE))
    add("--threads", "--hilos", type=_number(int), default=4,
        help=t("parallel downloads (default 4, shared rate limit)"))
    add("--rps", type=_number(float), default=1.0, help=t("requests per second to Wayback (default 1.0)"))
    add("--rps-cdx", type=_number(float), default=0.35, help=t("requests per second to the CDX index (default 0.35)"))
    add("--timeout", type=_number(float), help=t("response timeout in seconds (default 45, index 150)"))
    add("--retries", "--reintentos", type=count, default=4,
        help=t("retries per request on network failures (default 4)"))
    add("--proxy", action="append", default=[], help=t("proxy (repeatable)"))
    add("--proxies", type=Path, help=t("file with one proxy per line"))
    add("--insecure", "--inseguro", action="store_true",
        help=t("do not verify SSL certificates (only if your proxy requires it)"))
    add("--no-cdn", "--sin-cdn", action="store_true", help=t("do not try Twitter's live CDN, only Wayback"))
    add("--profile-images", "--perfil", action="store_true",
        help=t("also download profile pictures and banners"))
    add("--no-thumbnails", "--sin-miniaturas", action="store_true",
        help=t("do not download video thumbnails"))
    add("--max-captures", "--max-capturas", type=_number(int), default=4,
        help=t("captures to try per tweet (default 4)"))
    add("--no-syndication", "--sin-syndication", action="store_true",
        help=t("do not use the cdn.syndication fallback"))
    add("--no-profiles", "--sin-perfiles", action="store_true",
        help=t("skip archived profiles and timelines"))
    add("--no-aliases", "--sin-alias", action="store_true",
        help=t("skip checks for historical handles"))
    add("--max-pages", "--max-paginas", type=count, default=600,
        help=t("profile pages to scan per account (default 600)"))
    add("--list-only", "--solo-lista", action="store_true",
        help=t("with -l, skip account searches for users found in the list"))
    add("--force", "--forzar", action="store_true",
        help=t("also retry items marked as missing or empty"))
    add("--limit", "--limite", type=count, default=0, help=t("process only N items (for testing)"))
    add("--max-requests", "--max-peticiones", type=count,
        help=t("HTTP request limit across all workers, including redirects and retries"))
    add("--open", "--abrir", action="store_true", help=t("open the gallery when finished"))
    lang_help = t("language of messages and of the gallery: en or es (default: system language)")
    # Preserve --lang when it precedes the command.
    add("--lang", "--idioma", choices=LANGS, default=argparse.SUPPRESS, help=lang_help)
    add("-v", "--verbose", action="store_true", help=t("show more detail"))

    prog = "python wayback.py" if FROM_SOURCE else "waybackpro"
    examples = t("EXAMPLES") if get_lang() == "es" else EXAMPLES_EN
    parser = argparse.ArgumentParser(
        prog=prog,
        description=t("WaybackPro {version}: recover tweets, photos and videos archived in the Wayback Machine.",
                      version=__version__),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=t("examples") + ":" + examples.replace("python wayback.py", prog),
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--lang", "--idioma", choices=LANGS, help=lang_help)
    commands = parser.add_subparsers(dest="cmd", metavar=t("command"))

    def command(name, help_text):
        alias = COMMANDS[name]
        return commands.add_parser(name, aliases=[alias] if alias else [], parents=[common], help=help_text)

    def account_options(subparser, *, required=False):
        subparser.add_argument("-u", "--user", "--usuario", action="extend", nargs="+", required=required, default=[],
                               help=t("Twitter/X handles or profile and tweet links (repeatable)"))
        if not required:
            subparser.add_argument("-l", "--links", action="append", default=[], help=t(".txt file with links (repeatable)"))
        subparser.add_argument("--from", "--desde", dest="since", help=t("first year or date, e.g. 2019 or 20190601"))
        subparser.add_argument("--to", "--hasta", dest="until", help=t("last year or date"))

    account_options(command("all", t("full process: search → tweets → media → gallery")))
    account_options(command("search", t("only search Wayback (CDX) for a user's captures")), required=True)

    subparser = command("add", t("import link lists, captures or photos already downloaded"))
    subparser.add_argument("paths", nargs="+", type=Path, help=t("files or folders to import"))
    subparser = command("reuse", t("recover matching media from other local projects without network access"))
    subparser.add_argument("paths", nargs="+", type=Path, help=t("source project directories"))

    command("tweets", t("download pending tweets"))
    command("media", t("download pending photos/videos"))
    subparser = command("retry", t("retry failed tweets and media"))
    subparser.add_argument("--index-only", "--solo-indice", action="store_true",
                           help=t("resume incomplete searches without starting the download queue"))
    command("reanalyze", t("scan saved captures offline for additional media"))
    subparser = command("verify", t("check for missing captures and media files and compare recorded media sizes"))
    subparser.add_argument("--hash", action="store_true", help=t("also compare media files with their saved SHA-256 hashes"))
    command("gallery", t("rebuild the gallery, CSV, JSON and missing files report"))
    command("status", t("show the project summary"))
    command("projects", t("list projects"))
    return parser


def _expand_shortcut(argv):
    argv = list(argv)
    index = 0
    while index < len(argv):
        value = argv[index]
        flag, separator, _ = value.partition("=")
        if flag in ("--lang", "--idioma"):
            index += 1 if separator else 2
            continue
        if flag in ("-u", "--user", "--usuario"):
            argv.insert(index, "all")
        elif normalize_links(value).lstrip().lower().startswith(("@", "[", "https://", "http://")):
            argv[index:index] = ["all", "-u"]
        break
    return argv


def _account_link(url):
    wb = parse_wayback(url)
    original = wb[2] if wb else url
    host = re.match(r"https?://(?:(?:www|mobile|m)\.)?(?:twitter|x)\.com/(?:#!/)?", original, re.I)
    if not host:
        return None, None
    path = re.split(r"[?#]", original[host.end():], 1)[0].rstrip("/")
    status = parse_status(original[:host.end()] + path)
    if status:
        return status
    profile = re.fullmatch(r"([A-Za-z0-9_]{1,30})(?:/media|/with_replies)?", path)
    if profile and profile[1].lower() not in ("i", "home", "search", "explore", "settings", "login", "intent"):
        return profile[1], None
    return None, None


def _accounts(values):
    users, tweets = {}, {}
    text = normalize_links(" ".join(values))
    text = re.sub(r"@?\[[^\]]*\]\(\s*([^\s)]+)\s*\)", r"\1", text)
    for item in re.split(r"[,\s]+", text):
        if not item:
            continue
        if re.fullmatch(r"@?[A-Za-z0-9_]{1,30}", item):
            user = item.lstrip("@")
        else:
            url = next(urls_in_text(item), "")
            user, sid = _account_link(url)
            if sid:
                tweets[url] = sid
            elif not user:
                raise SystemExit(t("Enter a Twitter/X handle, profile link or tweet link."))
        if user:
            users.setdefault(user.lower(), user)
    return list(users.values()), tweets


def parse(argv) -> argparse.Namespace:
    args = build_parser().parse_args(_expand_shortcut(argv))
    args.cmd = ALIAS_TO_CMD.get(args.cmd, args.cmd)
    if args.cmd not in ("all", "search"):
        return args
    supplied = bool(args.user)
    args.user, args.tweet_links = _accounts(args.user)
    if supplied and not args.user and (args.cmd == "search" or not args.tweet_links):
        raise SystemExit(t("Enter a Twitter/X handle or a link that includes the account name."))
    return args


def resolve_project(args) -> str:
    if args.project:
        return sanitize(args.project)
    users = getattr(args, "user", None)
    if users:
        return sanitize("_".join(users))
    if getattr(args, "tweet_links", None):
        return "tweet_" + next(iter(args.tweet_links.values()))
    links = getattr(args, "links", None)
    if links:
        return sanitize(Path(links[0]).stem)
    existing = list_projects(args.folder)
    if len(existing) == 1:
        return existing[0]
    if existing:
        raise SystemExit(t("Name the project with -p. Existing projects: {names}", names=", ".join(existing)))
    raise SystemExit(t("Give a user (-u), a links file (-l) or a project (-p)."))


def make_config(args, project: str) -> Config:
    proxies = list(args.proxy) + proxies_from_env()
    if args.proxies:
        for line in args.proxies.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                proxies.append(line)
    return Config(
        project_dir=args.folder / project,
        threads=args.threads,
        rps_wayback=args.rps,
        rps_cdx=args.rps_cdx,
        timeout=args.timeout or 45,
        index_timeout=args.timeout or 150,
        retries=args.retries,
        proxies=proxies,
        insecure=args.insecure,
        cdn=not args.no_cdn,
        profile_images=args.profile_images,
        thumbnails=not args.no_thumbnails,
        max_captures=args.max_captures,
        syndication=not args.no_syndication,
        profiles=not args.no_profiles and args.max_pages > 0,
        aliases=not args.no_aliases,
        max_pages=args.max_pages,
        expand=not args.list_only,
        since=_year(getattr(args, "since", None)),
        until=_year(getattr(args, "until", None), end=True),
        force=args.force,
        limit=args.limit,
        max_requests=args.max_requests,
        verbose=args.verbose,
        lang=get_lang(),
    )


def _year(value, end=False):
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    # CDX accepts a year prefix for the start date but needs an inclusive end time.
    if end and len(digits) == 4:
        return digits + "1231235959"
    return digits or None


NEEDS_PROJECT = ("status", "gallery", "retry", "reanalyze", "tweets", "media", "verify", "reuse")


def _search(args, arch):
    cfg, ui = arch.cfg, arch.ui
    users = list(args.user)
    links = args.links if args.cmd == "all" else []
    tweets = args.tweet_links if args.cmd == "all" else {}
    if links and not cfg.expand and not users:
        cfg.profiles = False
        arch.begin_list_scope()

    for url in tweets:
        arch.add_link(url)
    already_tried = 0
    if tweets:
        # Save pending searches before a dated replay can exhaust the request limit.
        if users:
            arch.plan_search(users, args.user)
        already_tried = arch.fetch_dated_links(sid for url, sid in tweets.items() if ts_from_url(url))

    for path in links:
        ui.title(t("Reading {path}", path=path))
        counts = arch.import_paths([path], exclude=[ROOT])
        ui.info(t("  {tweets} tweet links, {media} media links", tweets=counts["tweet"], media=counts["media"]))
    if links and cfg.expand:
        known = {user.lower() for user in users}
        extra = [user for user in arch.users_from_tweets() if user.lower() not in known]
        if extra:
            ui.info(t("Searching all archived posts by {users}. Use --list-only to skip this step.",
                      users=", ".join("@" + user for user in extra)))
            users.extend(extra)

    if not users:
        return already_tried
    known = set(arch.db.meta_get("users", []))
    arch.db.meta_set("users", sorted(known | set(users), key=str.lower))
    arch.plan_search(users, args.user)
    arch.discover(users, cfg.since, cfg.until)
    if cfg.aliases and args.user:
        users.extend(arch.discover_aliases(args.user, cfg.since, cfg.until))
    if cfg.profiles:
        arch.discover_pages(users, cfg.since, cfg.until, cfg.max_pages)
    return already_tried


def _execute(args, arch):
    cfg, ui = arch.cfg, arch.ui
    cmd = args.cmd
    if cmd == "tweets":
        arch.fetch_tweets(already_tried=0)
        return
    if cmd == "media":
        arch.fetch_media()
        return
    if cmd == "reanalyze":
        arch.reanalyze()
        return
    if cmd == "add":
        ui.title(t("Importing existing files"))
        counts = arch.import_paths(args.paths, exclude=[ROOT])
        summary = t("  Tweet links: {tweets}, media links: {media}, captures already downloaded: {snapshots}, "
                    "photos/videos already downloaded: {files}", tweets=counts["tweet"], media=counts["media"],
                    snapshots=counts["snapshots"], files=counts["media_files"])
        if counts["invalid"]:
            summary = join_messages(summary, t(", invalid files (not an image): {n}", n=counts["invalid"]))
        ui.ok(summary)
        return
    if cmd == "reuse":
        result = reuse_media(arch, args.paths)
        ui.info(t("Reused {copied} files. Rejected {invalid} candidates. Still missing {unavailable}.", **result))
        return
    if cmd == "verify":
        ui.title(t("Verifying downloaded files"))
        counts = arch.verify(rehash=args.hash)
        ui.ok(t("  {ok} verified, {missing} missing, {damaged} damaged", **counts))
        if counts["missing"] or counts["damaged"]:
            ui.warn(t("  Marked as pending. Run 'retry' to recover missing captures and media."))
        return

    if cmd == "search":
        _search(args, arch)
        return
    if cmd == "retry":
        arch.redo_incomplete_discovery(cfg.max_pages)
        if args.index_only:
            return
        arch.reanalyze()
        already_tried = 0
    elif cmd == "all":
        already_tried = _search(args, arch)
    else:
        return

    if cfg.profiles:
        arch.fetch_pages()
    arch.fetch_tweets(already_tried=already_tried)
    arch.fetch_media()
    if not arch.has_transient_failures() or cfg.limit or arch.client.index_paused:
        return

    ui.title(t("Retrying downloads after network errors"))
    if not arch.list_only:
        arch.redo_incomplete_discovery(cfg.max_pages)
    if cfg.profiles:
        arch.fetch_pages()
    arch.fetch_tweets()
    arch.fetch_media()


def run(args, ui: UI) -> int:
    if args.cmd == "projects":
        projects = list_projects(args.folder)
        ui.plain("\n".join(projects) if projects else t("No projects yet."))
        return 0
    project = resolve_project(args)
    cfg = make_config(args, project)
    if args.cmd in NEEDS_PROJECT and not cfg.db_path.exists():
        cfg.adopt_legacy_files()
        if not cfg.db_path.exists():
            raise SystemExit(t("Project '{name}' does not exist in {folder}", name=project, folder=args.folder))

    with closing(Archiver(cfg, ui)) as arch:
        clock = Clock()
        ui.info(t("Project: {name}  →  {folder}", name=project, folder=cfg.project_dir))
        if cfg.proxies:
            ui.info(t("Proxies in use: {n}", n=len(cfg.proxies)))
        try:
            _execute(args, arch)
        except RequestLimit:
            ui.info(t("HTTP request limit reached ({n}). Progress saved.", n=arch.client.request_count))
        except (Stopped, KeyboardInterrupt):
            arch.stop.set()
            ui.warn(t("\nStopped. All progress was saved: run the same command again to continue."))
            return 130
        finally:
            if args.cmd != "status":
                write_all(cfg, arch.db, project)
                ui.info(t("Gallery: {path}", path=cfg.gallery_path))
            ui.title(t("Summary"))
            for line in arch.summary_lines():
                ui.plain(join_messages("  ", line))
            if args.cmd not in ("status", "gallery"):
                ui.plain(t("  Time: {duration}", duration=fmt_duration(clock.elapsed())))
            if args.cmd != "status" and arch.has_transient_failures():
                ui.warn(t("  Some items or searches are pending. Run 'retry' to continue."))
            ui.plain(t("  Unrecovered items and incomplete searches: {path}", path=cfg.missing_path))
            if args.open:
                webbrowser.open(cfg.gallery_path.resolve().as_uri())
    return 0


def _ask(prompt: str, default: str = "") -> str:
    value = input(prompt).strip().strip('"').strip("'")
    return value or default


def _pick_project(base: Path) -> str | None:
    projects = list_projects(base)
    if not projects:
        print(t("No projects yet."))
        return None
    for i, project in enumerate(projects, 1):
        print(f"  {i}) {project}")
    choice = _ask(t("Project number: "))
    if choice.isdigit() and 1 <= int(choice) <= len(projects):
        return projects[int(choice) - 1]
    return None


PROJECT_COMMANDS = {"4": "retry", "5": "gallery", "6": "status", "8": "reuse"}

MENU_LINES = (
    "\n  Recovery",
    "  1) Search and download by account",
    "  2) Download from a links file (.txt)",
    "  3) Import existing files and folders",
    "\n  Projects",
    "  4) Retry failed downloads",
    "  5) Build and open the gallery",
    "  6) Check progress",
    "  8) Reuse matching files from another project offline",
    "\n  Options",
    LANGUAGE_SWITCH,
    "  0) Exit",
)


def menu(ui: UI) -> int:
    try:
        while True:
            print(f"\nWaybackPro {__version__}  ·  {t('tweets, photos and videos from the archive')}")
            for line in MENU_LINES:
                print(t(line))
            choice = _ask(t("\nChoose an option: "))
            if choice.lower() in ("0", "q", "exit", "salir"):
                return 0
            if choice == "7":
                set_lang("en" if get_lang() == "es" else "es")
                continue
            if choice == "1":
                user = _ask(t("Twitter/X handle or link (additional names are optional): "))
                if not user:
                    continue
                since = _ask(t("From which year? (Enter = everything): "))
                until = _ask(t("Until which year? (Enter = everything): "))
                argv = ["all", "-u", user]
                if since:
                    argv += ["--from", since]
                if until:
                    argv += ["--to", until]
                argv.append("--open")
            elif choice == "2":
                path = _ask(t("Drag the .txt file with the links here and press Enter: "))
                if not path:
                    continue
                name = _ask(t("Project name (Enter = {name}): ", name=sanitize(Path(path).stem)))
                argv = ["all", "-l", path, "--open"] + (["-p", name] if name else [])
            elif choice == "3":
                path = _ask(t("Folder or file to import (Enter = {path}): ", path=IMPORT_DEFAULT), str(IMPORT_DEFAULT))
                name = _ask(t("Name of the project to import into: "))
                if not name:
                    continue
                argv = ["add", path, "-p", name]
            elif choice in PROJECT_COMMANDS:
                project = _pick_project(DEFAULT_BASE)
                if not project:
                    continue
                cmd = PROJECT_COMMANDS[choice]
                argv = [cmd]
                if cmd == "reuse":
                    folder = _ask(t("Source project folder with project.db: "))
                    if not folder:
                        continue
                    argv.append(folder)
                argv.extend(["-p", project])
                if cmd != "status":
                    argv.append("--open")
            else:
                continue
            try:
                run(parse(argv), ui)
            except SystemExit as e:
                if e.code not in (0, None):
                    ui.err(e.code)
            except KeyboardInterrupt:
                pass
            _ask(t("\nPress ENTER to return to the menu…"))
    except EOFError:
        return 0


def _lang_from_argv(argv) -> str | None:
    for i, arg in enumerate(argv):
        flag, sep, value = arg.partition("=")
        if flag in ("--lang", "--idioma"):
            if sep:
                return value
            if i + 1 < len(argv):
                return argv[i + 1]
    return None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    set_lang(_lang_from_argv(argv) or detect())
    if sys.version_info < (3, 9):
        print(t("Python 3.9 or newer is required."))
        return 1
    ui = UI(verbose="-v" in argv or "--verbose" in argv)
    try:
        if not argv:
            return menu(ui)
        args = parse(argv)
        if not args.cmd:
            build_parser().print_help()
            return 0
        return run(args, ui)
    except KeyboardInterrupt:
        return 130
    finally:
        ui.close()
