from __future__ import annotations

import html as htmlmod
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import unquote


WAYBACK_RE = re.compile(r"^https?://(?:web\.)?archive\.org/web/(\d{1,14})([a-z]{2}_)?/+(.*)$", re.I)
STATUS_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:twitter|x)\.com/(?:#!/)?(?:i/web/|i/)?(?:([A-Za-z0-9_]{1,30})/)?status(?:es)?/(\d{6,25})",
    re.I,
)
URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>|\\]+", re.I)
TWITTER_EPOCH_MS = 1288834974657


def parse_wayback(url: str):
    """'https://web.archive.org/web/2022...im_/https://x' -> (ts, 'im_', 'https://x'), or None."""
    m = WAYBACK_RE.match(url.strip())
    if not m:
        return None
    ts, mod, orig = m.group(1), m.group(2) or "", m.group(3)
    orig = re.sub(r"^(https?):/+", r"\1://", orig, flags=re.I)
    if not re.match(r"^[a-z][a-z0-9+.-]*://", orig, re.I):
        orig = "https://" + orig.lstrip("/")
    return ts, mod, orig


def wayback_url(base: str, ts: str, mod: str, original: str) -> str:
    return f"{base.rstrip('/')}/web/{ts}{mod}/{original}"


def ts_from_url(url: str):
    match = WAYBACK_RE.match(url.strip())
    return match[1] if match else None


def parse_status(url: str):
    """Tweet URL -> (user or None, status_id), or None if it is not a tweet URL."""
    m = STATUS_RE.search(url)
    if not m:
        return None
    user = m.group(1)
    if user and user.lower() in ("i", "web", "statuses"):
        user = None
    return user, m.group(2)


def normalize_links(text: str) -> str:
    """Unescape pasted URLs without decoding ordinary query parameters twice."""
    if "\\" in text:
        text = re.sub(r"\\+([:/_?.&=#-])", r"\1", text)
        text = re.sub(r"\\u002[fF]", "/", text).replace("\\u0026", "&")
    if "&" in text:
        text = htmlmod.unescape(text)
    if "%" in text:
        text = re.sub(r"""https?%3a%2f%2f[^\s"'<>|\\)]+""", lambda m: unquote(m.group()), text, flags=re.I)
    return re.sub(r"[,;](?=https?://)", " ", text, flags=re.I)


def urls_in_text(text: str):
    for m in URL_IN_TEXT_RE.finditer(normalize_links(text)):
        yield m.group(0).rstrip(").,;]}>\"'\x60")


def snowflake_datetime(sid):
    try:
        n = int(sid)
    except (TypeError, ValueError):
        return None
    if n < 30_000_000_000:  # tweets before Nov 2010 are not snowflakes
        return None
    ms = (n >> 22) + TWITTER_EPOCH_MS
    try:
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_created(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        n = float(value)
        if n > 1e12:  # milliseconds
            n /= 1000
        try:
            return datetime.fromtimestamp(n, tz=timezone.utc).isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    try:
        date = datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        try:
            date = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone.utc).isoformat(timespec="seconds")


def sniff(data: bytes):
    if not data or len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp":
        return "mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    return None


_WB_ERROR_MARKERS = (
    b"wayback machine has not archived",
    b"this url has been excluded from the wayback machine",
    b"<title>wayback machine</title>",
    b"hrm. the wayback machine",
)
_TW_ERROR_MARKERS = (
    b"sorry, that page doesn",
    b"sorry, that page does not exist",
    b"esta p\xc3\xa1gina no existe",
    b"account suspended",
    b"this account doesn",
    b"hmm...this page doesn",
)


def _load_json(text: str):
    payload = text.lstrip().lstrip("\ufeff").lstrip()
    if payload.startswith(")]}'"):
        payload = payload[4:]
    try:
        return json.loads(payload)
    except ValueError:
        return None


_JSON_VIEW = re.compile(
    r"""<div\b[^>]*\bid=["']jsonview["'][^>]*>\s*(?:<h2\b[^>]*>[^<]*</h2>\s*)?<pre\b[^>]*>(.*?)</pre>""",
    re.I | re.S,
)


def _snapshot_text(body: bytes, kind: str):
    text = body.decode("utf-8", "replace")
    if kind == "html" and re.search(r"""\bid=["']jsonview["']""", text[:300_000], re.I):
        view = _JSON_VIEW.search(text)
        # A broken viewer can still show unrelated profile and reply images.
        return (htmlmod.unescape(view.group(1)) if view else ""), "json"
    return text, kind


def classify(body: bytes) -> str:
    if not body or len(body.strip()) < 20:
        return "empty"
    head = body[:4096].lstrip()
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:].lstrip()
    if head.startswith(b")]}'"):
        head = head[4:].lstrip()
    if head[:1] in (b"{", b"["):
        return "json"
    if sniff(body):
        return "binary"
    low = body[:300_000].lower()
    if b'id="jsonview"' in low or b"id='jsonview'" in low:
        return "html"
    if any(m in low for m in _WB_ERROR_MARKERS):
        return "error"
    if b"<html" in low[:20000] or b"<!doctype" in low[:2000] or b"<meta" in low[:20000]:
        if any(m in low for m in _TW_ERROR_MARKERS) and b"tweet-text" not in low:
            return "error"
        return "html"
    return "text"


_BLOB_REPL = (
    ("\\/", "/"), ("\\u002F", "/"), ("\\u002f", "/"), ("\\u0026", "&"), ("\\u003d", "="), ("\\u003D", "="),
    ("&amp;", "&"), ("&#x2F;", "/"), ("&#x2f;", "/"), ("&#47;", "/"), ("&#58;", ":"), ("&quot;", '"'),
)


def normalize_blob(text: str) -> str:
    for escaped, plain in _BLOB_REPL:
        text = text.replace(escaped, plain)
    if "%2F" in text or "%2f" in text:
        # Retain the original URLs alongside links embedded in query parameters.
        text += "\n" + re.sub(r"%(?:2[fF]|3[aAfFdD]|26)", lambda m: unquote(m[0]), text)
    return text


_WB = (r"(?<![A-Za-z0-9_.-])(?:(?:(?:https?:)?//(?:web\.)?archive\.org)?"
       r"/web/(\d{1,14})(?:[a-z]{2}_)?/+)?(?:(?:https?:)?//)?")
_MEDIA_QUERY = r"\?[^\s\"'<>\\)#]*"
PBS_MEDIA_RE = re.compile(
    _WB + r"pbs\.twimg\.com/media/([A-Za-z0-9_-]{8,40})(?![A-Za-z0-9_/-])"
    r"(\.(?:jpe?g|png|gif|webp))?((?::[a-z0-9]+)?(?:" + _MEDIA_QUERY + r")?)",
    re.I,
)
VIDEO_RE = re.compile(
    _WB + r"video\.twimg\.com/((?:ext_tw_video|amplify_video|tweet_video|dm_video|dm_gif)/"
    r"[^\s\"'<>\\?#)]+?\.(?:mp4|m3u8))(?=$|[\s\"'<>\\?#),;])(" + _MEDIA_QUERY + r")?",
    re.I,
)
THUMB_RE = re.compile(
    _WB + r"pbs\.twimg\.com/((ext_tw_video_thumb|amplify_video_thumb|tweet_video_thumb)/"
    r"[^\s\"'<>\\?#:]+?)(\.(?:jpe?g|png|webp)|(?=\?))((?::[a-z0-9]+)?(?:" + _MEDIA_QUERY + r")?)",
    re.I,
)
AVATAR_RE = re.compile(
    _WB + r"pbs\.twimg\.com/profile_images/(\d+)/([^\s\"'<>\\/?]+?)"
    r"(?:_(?:normal|bigger|mini|reasonably_small|400x400|200x200|x96))?\.(jpe?g|png|gif|webp)",
    re.I,
)
BANNER_RE = re.compile(_WB + r"pbs\.twimg\.com/profile_banners/(\d+)/(\d+)", re.I)

QUALITY_NAMES = ["original", "large", "standard", "medium", "small", "thumbnail"]


def photo_quality(url: str) -> int:
    path, _, query = url.lower().partition("?")
    name = re.search(r"(?:^|&)name=([^&]+)", query)
    size = name.group(1) if name else path.rpartition(":")[2]
    if size in ("orig", "4096x4096"):
        return 0
    if size in ("large", "2048x2048"):
        return 1
    if size in ("medium", "900x900", "1200x1200"):
        return 3
    if size in ("small", "680x680", "360x360"):
        return 4
    if size in ("thumb", "tiny", "240x240", "120x120", "150x150"):
        return 5
    return 2


def video_area(url: str) -> int:
    m = re.search(r"/(\d{2,4})x(\d{2,4})/", url.partition("?")[0])
    return int(m.group(1)) * int(m.group(2)) if m else 0


def is_video_file(url: str) -> bool:
    """Only standalone MP4s qualify. HLS playlists and audio tracks can still identify a video."""
    path = url.partition("?")[0].partition("#")[0]
    return path.lower().endswith(".mp4") and not re.search(
        r"/(?:mp4a|aud|pl)/|/(?:init|audio)\.mp4$", path, re.I)


def _norm_ext(extension):
    if not extension:
        return None
    extension = extension.lower().lstrip(".")
    return "jpg" if extension == "jpeg" else extension


class MediaBag:
    def __init__(self):
        self.items: dict[str, dict] = {}

    def add(self, key, kind, url, ext=None, ts=None):
        item = self.items.get(key)
        if item is None:
            item = self.items[key] = {"key": key, "kind": kind, "ext": ext, "urls": [], "ts": []}
        if ext and not item["ext"]:
            item["ext"] = ext
        if url and url not in item["urls"]:
            item["urls"].append(url)
        if ts and ts not in item["ts"]:
            item["ts"].append(ts)

    def merge(self, other: "MediaBag"):
        for item in other.items.values():
            for url in item["urls"] or [None]:
                self.add(item["key"], item["kind"], url, item["ext"])
            for stamp in item["ts"]:
                self.add(item["key"], item["kind"], None, None, stamp)

    def __len__(self):
        return len(self.items)

    def values(self):
        return list(self.items.values())


def extract_media(text: str, include_profile: bool = False, thumbs: bool = True) -> MediaBag:
    bag = MediaBag()
    blob = normalize_blob(text)

    def add_link(match, key, kind, host, path, ext=None):
        prefix = match.group(0).lower().partition(host)[0]
        url = ("http://" if prefix.endswith("http://") else "https://") + host + "/" + path
        ts = match.group(1)
        bag.add(key, kind, url, ext, ts)
        if ts:
            bag.add(key, kind, wayback_url("https://web.archive.org", ts, "id_", url))

    for m in PBS_MEDIA_RE.finditer(blob):
        mid, ext, suffix = m.group(2), m.group(3), m.group(4)
        if re.search(r"_(?:normal|bigger|mini|\d{2,4}x\d{2,4})$", mid):
            continue  # Older exports stored avatars under /media/.
        hint = _norm_ext(ext)
        fm = re.search(r"[?&]format=(jpe?g|png|gif|webp)(?:&|$)", suffix, re.I)
        if fm:
            hint = hint or _norm_ext(fm.group(1))
        add_link(m, mid, "photo", "pbs.twimg.com", f"media/{mid}{ext or ''}{suffix}", hint)
    for m in VIDEO_RE.finditer(blob):
        path = m.group(2)
        url_path = path + (m.group(3) or "")
        vm = re.match(r"(ext_tw_video|amplify_video|dm_video)/(\d{1,25})/", path, re.I)
        if vm:
            add_link(m, f"video:{vm.group(2)}", "video", "video.twimg.com", url_path, "mp4")
            continue
        gm = re.fullmatch(r"(?:tweet_video|dm_gif)/(?:\d+/)?([A-Za-z0-9_-]+)\.(?:mp4|m3u8)", path, re.I)
        if gm:
            add_link(m, f"gif:{gm.group(1)}", "gif", "video.twimg.com", url_path, "mp4")
    for m in THUMB_RE.finditer(blob):
        ts, path, family = m.group(1), m.group(2), m.group(3).lower()
        url_path = path + m.group(4) + (m.group(5) or "")
        if family == "tweet_video_thumb":
            name = path.partition("/")[2]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                continue
            bag.add(f"gif:{name}", "gif", f"https://video.twimg.com/tweet_video/{name}.mp4", "mp4", ts)
        else:
            match = re.match(r"\w+/(\d+)/", path)
            if not match:
                continue
            # A thumbnail may be the only trace of a video in older HTML.
            name = match[1]
            bag.add(f"video:{name}", "video", None, "mp4", ts)
        if thumbs:
            add_link(m, f"mini:{name}", "thumbnail", "pbs.twimg.com", url_path)

    if not include_profile:
        return bag
    for match in AVATAR_RE.finditer(blob):
        ts, user_id, name, ext = match.groups()
        ext = _norm_ext(ext)
        url = f"https://pbs.twimg.com/profile_images/{user_id}/{name}.{ext}"
        bag.add(f"avatar:{user_id}", "avatar", url, ext, ts)
    for match in BANNER_RE.finditer(blob):
        ts, user_id, stamp = match.groups()
        url = f"https://pbs.twimg.com/profile_banners/{user_id}/{stamp}"
        bag.add(f"banner:{user_id}_{stamp}", "banner", url, None, ts)
    return bag


def media_spec(item: dict) -> dict:
    key, kind = item["key"], item["kind"]
    urls = _uniq((parse_wayback(u) or (None, None, u))[2] for u in item.get("urls") or [])
    if kind == "photo":
        ext = item.get("ext") or "jpg"
        prefix = f"pbs.twimg.com/media/{key}"
        url = "https://" + prefix
        variants = [
            f"{url}?format={ext}&name=orig", f"{url}.{ext}:orig", f"{url}.{ext}",
            f"{url}?format={ext}&name=large", f"{url}.{ext}:large",
        ]
        seen = sorted(urls, key=photo_quality)
        direct = sorted(_uniq(seen + variants), key=photo_quality)
        cdn = _uniq([variants[0]] + seen)[:2]
        return {"cdn": cdn, "direct": direct, "cdx_prefix": prefix, "base": key}
    if kind == "video":
        vid = key.split(":", 1)[1]
        # A lower resolution may be the only surviving copy.
        seen = sorted((u for u in urls if is_video_file(u)),
                      key=video_area, reverse=True)
        paths = _uniq(u.partition("?")[0] for u in seen)
        tagged = {u.partition("?")[0]: u for u in seen if "?" in u}
        cdn = _uniq([tagged.get(path, path) for path in paths] + paths + seen)[:6]
        cdn.sort(key=video_area, reverse=True)
        direct = sorted(_uniq(seen + paths), key=video_area, reverse=True)
        families = _uniq(m.group(1).lower() for u in urls if (m := re.match(
            r"https?://video\.twimg\.com/(ext_tw_video|amplify_video|dm_video)/", u, re.I)))
        prefixes = [f"video.twimg.com/{family}/{vid}/" for family in
                    families or ("ext_tw_video", "amplify_video")]
        return {"cdn": cdn, "direct": direct, "cdx_prefix": prefixes, "base": f"video_{vid}"}
    if kind == "gif":
        name = key.split(":", 1)[1]
        u = f"https://video.twimg.com/tweet_video/{name}.mp4"
        seen = [v for v in urls if v.partition("?")[0].lower().endswith(".mp4")]
        paths = _uniq(v.partition("?")[0] for v in seen)
        direct = _uniq([v for v in seen if "?" in v] + seen + paths + [u])
        prefixes = _uniq([v.partition("://")[2][:-4] for v in paths]
                         + [f"video.twimg.com/tweet_video/{name}"])
        return {"cdn": direct[:3], "direct": direct,
                "cdx_prefix": prefixes, "base": f"gif_{name}"}
    url = urls[0] if urls else ""
    if kind == "thumbnail":
        path = url.partition("?")[0]
        path = re.sub(r":[a-z0-9]+$", "", path, flags=re.I)
        ext = re.search(r"\.(jpe?g|png|webp)$", path, flags=re.I)
        fmt = re.search(r"[?&]format=(jpe?g|png|webp)(?:&|$)", url, flags=re.I)
        image_format = _norm_ext((fmt or ext).group(1)) if fmt or ext else "jpg"
        stem = path[:ext.start()] if ext else path
        original = f"{stem}?format={image_format}&name=orig"
        cdn = [original, url] if url else []
        if path != stem:
            cdn.append(path)
            urls.append(path)
        if url:
            urls.append(original)
        prefix = re.sub(r"^https?://", "", stem)
        return {"cdn": _uniq(cdn), "direct": _uniq(urls), "cdx_prefix": prefix, "base": "mini_" + key.split(":", 1)[1]}
    if kind == "avatar":
        num = key.split(":", 1)[1]
        sized = re.sub(r"(\.\w+)$", r"_400x400\1", url)
        return {"cdn": _uniq([url, sized]), "direct": _uniq([url, sized] + urls),
                "cdx_prefix": f"pbs.twimg.com/profile_images/{num}/", "base": f"avatar_{num}"}
    if kind == "banner":
        variants = _uniq([url + "/1500x500", url])
        return {"cdn": variants, "direct": variants.copy(),
                "cdx_prefix": re.sub(r"^https?://", "", url), "base": "banner_" + key.split(":", 1)[1]}
    return {"cdn": urls[:1], "direct": urls[:3], "cdx_prefix": None, "base": re.sub(r"[^A-Za-z0-9_-]", "_", key)}


def rank_cdx_rows(kind: str, rows: list[dict]) -> list[dict]:
    rows = [r for r in rows if isinstance(r.get("original"), str) and r["original"]]

    def size(r):
        try:
            return -int(r.get("length") or 0)
        except (ValueError, TypeError):
            return 0

    if kind == "photo":
        return sorted(rows, key=lambda r: (photo_quality(r["original"]), size(r)))
    if kind in ("video", "gif"):
        rows = [r for r in rows if ".mp4" in r["original"].lower()]
        return sorted(rows, key=lambda r: (-video_area(r["original"]), size(r)))
    return sorted(rows, key=size)


def _uniq(seq):
    return list(dict.fromkeys(item for item in seq if item))


def _dig(obj, *path):
    for p in path:
        if isinstance(obj, dict):
            obj = obj.get(p)
        elif isinstance(obj, list) and isinstance(p, int) and -len(obj) <= p < len(obj):
            obj = obj[p]
        else:
            return None
    return obj


def _expand_text(text, entities):
    if not text or not isinstance(entities, dict):
        return text
    for u in entities.get("urls") or []:
        if isinstance(u, dict) and u.get("url") and u.get("expanded_url"):
            text = text.replace(u["url"], u["expanded_url"])
    for m in entities.get("media") or []:
        if isinstance(m, dict) and m.get("url"):
            text = text.replace(m["url"], "").rstrip()
    return htmlmod.unescape(text)


def _video_urls(variants):
    """An HLS playlist can identify a video whose archived MP4 has a different URL."""
    if not isinstance(variants, (list, tuple)):
        return
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        url = variant.get("src") or variant.get("url")
        if isinstance(url, str) and (".mp4" in url.lower() or ".m3u8" in url.lower()
                                     or variant.get("content_type") == "video/mp4"):
            yield url


def _media_entities(node):
    for items in (_dig(node, "extended_entities", "media"), node.get("mediaDetails"), _dig(node, "entities", "media")):
        if isinstance(items, list):
            yield from (item for item in items if isinstance(item, dict))


def media_urls_from_node(node: dict) -> list[str]:
    out = []
    if not isinstance(node, dict):
        return out
    for m in _media_entities(node):
        u = m.get("media_url_https") or m.get("media_url")
        if isinstance(u, str):
            out.append(u)
        out.extend(_video_urls(_dig(m, "video_info", "variants")))
    for p in node.get("photos") or []:
        if isinstance(p, dict) and isinstance(p.get("url"), str):
            out.append(p["url"])
    vid = node.get("video")
    if isinstance(vid, dict):
        out.extend(_video_urls(vid.get("variants")))
        if isinstance(vid.get("poster"), str):
            out.append(vid["poster"])
    return _uniq(out)


def _legacy_video_ids(node):
    ids = []
    for m in _media_entities(node):
        if m.get("type") != "video":
            continue
        key = re.fullmatch(r"7_(\d{1,25})", str(m.get("media_key") or ""))
        vid = key.group(1) if key else str(m.get("id_str") or m.get("id") or "")
        if not re.fullmatch(r"[0-9]{1,25}", vid):
            continue
        links = list(_video_urls(_dig(m, "video_info", "variants")))
        links.extend(u for u in (m.get("media_url_https"), m.get("media_url")) if isinstance(u, str))
        if not any(item["kind"] == "video" for item in extract_media(" ".join(links), thumbs=False).values()):
            ids.append(vid)
    return _uniq(ids)


_METRICS = {
    "favorite_count": "likes", "retweet_count": "retweets", "reply_count": "replies",
    "quote_count": "quotes", "conversation_count": "replies",
}
_V2_METRICS = {
    "like_count": "likes", "retweet_count": "retweets", "reply_count": "replies",
    "quote_count": "quotes", "impression_count": "views",
}


def _stats(metrics, keys):
    return {label: metrics[key] for key, label in keys.items() if isinstance(metrics.get(key), int)}


def _legacy_tweet(node, *, graphql=False):
    # GraphQL wraps the v1 fields but stores the author and long text separately.
    tweet = node["legacy"] if graphql else node
    text = tweet.get("full_text") or tweet.get("text")
    stats = _stats(tweet, _METRICS)
    if graphql:
        text = _dig(node, "note_tweet", "note_tweet_results", "result", "text") or text
        author = _dig(node, "core", "user_results", "result")
        handle = _dig(author, "legacy", "screen_name") or _dig(author, "core", "screen_name")
        name = _dig(author, "legacy", "name") or _dig(author, "core", "name")
        views = _dig(node, "views", "count")
        if views:
            stats["views"] = int(views) if str(views).isdigit() else views
    else:
        handle = _dig(tweet, "user", "screen_name")
        name = _dig(tweet, "user", "name")
    return {
        "text": _expand_text(text, tweet.get("entities")),
        "created_at": parse_created(tweet.get("created_at")),
        "user": handle,
        "name": name,
        "lang": tweet.get("lang"),
        "stats": stats,
        "media_urls": media_urls_from_node(tweet),
        "video_ids": _legacy_video_ids(tweet),
    }


def _v2_media_links(key, entry):
    links = [entry[f] for f in ("url", "preview_image_url") if isinstance(entry.get(f), str)]
    links.extend(_video_urls(entry.get("variants")))
    if not re.fullmatch(r"7_[0-9]{1,25}", key):
        return links
    video = "video:" + key[2:]
    expected = {video, "mini:" + key[2:]}
    matching = []
    for url in links:
        items = extract_media(url).items
        if video in items and items.keys() <= expected:
            matching.append(url)
    return matching


def _repost_source(post, users, media):
    sid, uid = str(post.get("id") or ""), str(post.get("author_id") or "")
    handle = users.get(uid, {}).get("username")
    if (not re.fullmatch(r"[0-9]{6,20}", sid) or not re.fullmatch(r"[1-9][0-9]{0,19}", uid)
            or not isinstance(handle, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,30}", handle)):
        return None
    missing = []
    for key in _dig(post, "attachments", "media_keys") or []:
        if not isinstance(key, str) or not re.fullmatch(r"(?:3|7|16)_[0-9]{1,25}", key):
            continue
        entry = media.get(key) or {}
        if key.startswith("3_"):
            usable = entry.get("url")
        else:
            usable = any(is_video_file(url) for url in _v2_media_links(key, entry))
        if not usable:
            missing.append(key)
    if missing:
        return {"source_sid": sid, "author_id": uid, "handle": handle, "keys": sorted(set(missing))}
    return None


def _v2_tweets(obj) -> list:
    if not isinstance(obj, dict) or "data" not in obj:
        return []
    includes = obj.get("includes") if isinstance(obj.get("includes"), dict) else {}
    data = obj["data"]
    tweets = [tweet for tweet in (data if isinstance(data, list) else [data]) if isinstance(tweet, dict)]
    tweets += [tweet for tweet in includes.get("tweets") or [] if isinstance(tweet, dict)]
    if not any(key in tweet for tweet in tweets for key in ("author_id", "attachments", "edit_history_tweet_ids")):
        return []
    media = {attachment.get("media_key"): attachment for attachment in includes.get("media") or [] if isinstance(attachment, dict)}
    users = {str(author.get("id")): author for author in includes.get("users") or [] if isinstance(author, dict)}
    by_id = {str(tweet.get("id")): tweet for tweet in tweets}
    out = []
    for tweet in tweets:
        sid = str(tweet.get("id") or "")
        if not sid or not ("text" in tweet or "note_tweet" in tweet or "attachments" in tweet):
            continue
        author = users.get(str(tweet.get("author_id"))) or {}
        urls = []
        # A retweet shares its source attachments. Quotes and replies do not.
        sources = [tweet]
        repost = None
        for ref in tweet.get("referenced_tweets") or []:
            if not isinstance(ref, dict) or ref.get("type") != "retweeted":
                continue
            source = by_id.get(str(ref.get("id")))
            if not source or str(source.get("id")) == sid:
                continue
            sources.append(source)
            repost = _repost_source(source, users, media)
        keys = [key for source in sources for key in (_dig(source, "attachments", "media_keys") or [])
                if isinstance(key, str)]
        keys.extend(entity["media_key"] for source in sources for entity in (_dig(source, "entities", "urls") or [])
                    if isinstance(entity, dict) and isinstance(entity.get("media_key"), str))
        video_ids = []
        for key in dict.fromkeys(keys):
            attachment = media.get(key) or {}
            links = _v2_media_links(key, attachment)
            urls.extend(links)
            if not links and re.fullmatch(r"7_[0-9]{1,25}", key) and attachment.get("type") in (None, "video"):
                video_ids.append(key[2:])
        text = _dig(tweet, "note_tweet", "text") or tweet.get("text") or ""
        for entity in _dig(tweet, "entities", "urls") or []:
            if not isinstance(entity, dict) or not entity.get("url"):
                continue
            if entity.get("media_key"):
                text = text.replace(entity["url"], "").rstrip()
            elif entity.get("expanded_url"):
                text = text.replace(entity["url"], entity["expanded_url"])
        out.append((sid, {
            "text": htmlmod.unescape(text) or None,
            "created_at": parse_created(tweet.get("created_at")),
            "user": author.get("username"),
            "name": author.get("name"),
            "lang": tweet.get("lang"),
            "stats": _stats(tweet.get("public_metrics") or {}, _V2_METRICS),
            "media_urls": urls,
            "video_ids": video_ids,
            "scoped_attachments": True,
            "repost": repost,
        }))
    return out


def _merge_fields(dst, src):
    if dst.get("user") and src.get("user") and dst["user"].lower() != src["user"].lower():
        return False
    for key in ("user", "name", "text", "created_at", "lang", "repost"):
        if src.get(key) and not dst.get(key):
            dst[key] = src[key]
    for key, value in src.get("stats", {}).items():
        dst.setdefault("stats", {}).setdefault(key, value)
    return True


def find_tweet_json(obj, sid: str):
    result = None
    for key, info in _iter_tweet_nodes(obj):
        if key != sid:
            continue
        if result is None:
            result = info
        elif _merge_fields(result, info):
            result["media_urls"] = _uniq(result["media_urls"] + info["media_urls"])
    return result


META_RE = re.compile(r"<meta\b[^>]*>", re.I)
ATTR_RE = re.compile(r"([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


def metas(doc: str) -> dict:
    out = {}
    for tag in META_RE.findall(doc[:400_000]):
        attrs = {m.group(1).lower(): (m.group(2) if m.group(2) is not None else m.group(3)) for m in ATTR_RE.finditer(tag)}
        k = attrs.get("property") or attrs.get("name") or attrs.get("itemprop")
        if k and "content" in attrs and k.lower() not in out:
            out[k.lower()] = htmlmod.unescape(attrs["content"])
    return out


def clean_html(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    s = re.sub(r"<a[^>]*u-hidden[^>]*>.*?</a>", "", s, flags=re.I | re.S)
    s = re.sub(r"<img[^>]*alt=\"([^\"]*)\"[^>]*>", r"\1", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = htmlmod.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def html_tweet_region(doc: str):
    # Exclude replies so their photos stay with their own tweets.
    for marker in ("permalink-tweet-container", "permalink-inner", 'class="main-tweet'):
        start = doc.find(marker)
        if start >= 0:
            break
    else:
        return None
    end = len(doc)
    for marker in ("replies-to", "permalink-replies", 'id="descendants"', "stream-container", 'class="replies'):
        i = doc.find(marker, start + 50)
        if 0 <= i < end:
            end = i
    return doc[start:end]


def parse_tweet_html(doc: str, sid: str, *, isolated: bool = False) -> dict:
    info = {"text": None, "created_at": None, "user": None, "name": None, "lang": None, "stats": {}}
    region = None if isolated else html_tweet_region(doc)
    scope = region or doc
    m = re.search(r"<p[^>]*class=\"[^\"]*\b(?:js-tweet-text|tweet-text)\b[^\"]*\"[^>]*>(.*?)</p>", scope, re.S | re.I)
    if m:
        info["text"] = clean_html(m.group(1))
        lm = re.search(r"\blang=\"([a-z-]+)\"", m.group(0))
        info["lang"] = lm.group(1) if lm else None
    if not info["text"]:
        m = re.search(r"<div class=\"tweet-text\"[^>]*data-id=\"%s\"[^>]*>(.*?)</div>\s*</div>" % re.escape(sid), doc, re.S | re.I)
        if m:
            info["text"] = clean_html(m.group(1))
    md = metas(doc)
    if not info["text"]:
        d = md.get("og:description") or md.get("twitter:description") or ""
        d = d.strip()
        if d and d[0] in "“\"«":
            info["text"] = d.strip("“”\"«» ").strip()
    m = re.search(r"data-time-ms=\"(\d{12,13})\"", scope) or re.search(r"data-time=\"(\d{9,10})\"", scope)
    if m:
        info["created_at"] = parse_created(m.group(1))
    m = re.search(r"data-screen-name=\"([A-Za-z0-9_]{1,30})\"", scope)
    if m:
        info["user"] = m.group(1)
    title = md.get("og:title") or ""
    m = re.match(r"^(.*?)\s+(?:on|en|sur|auf|em)\s+(?:Twitter|X)\b", title)
    if m:
        info["name"] = m.group(1).strip()
    for label, cls in (("retweets", "retweet"), ("likes", "favorite")):
        m = re.search(r"ProfileTweet-action--%s.*?data-tweet-stat-count=\"(\d+)\"" % cls, scope, re.S)
        if m:
            info["stats"][label] = int(m.group(1))
    return info


_MOBILE_TABLE = re.compile(r'<table\b[^>]*class="(?:main-)?tweet\b[^"]*"[^>]*>')


class _ViewerSources(HTMLParser):
    """Keep dated viewer URLs only for attachments identified by the API payload."""

    def __init__(self, bag):
        super().__init__()
        self.bag = bag

    def handle_starttag(self, tag, attrs):
        if tag not in ("img", "video", "source"):
            return
        src = (dict(attrs).get("src") or "").strip()
        if src.startswith("/web/"):
            src = "https://web.archive.org" + src
        elif src.startswith("//"):
            src = "https:" + src
        replay = parse_wayback(src)
        if not replay or len(replay[0]) != 14:
            return
        stamp, _, original = replay
        if not (PBS_MEDIA_RE.fullmatch(original) or VIDEO_RE.fullmatch(original)):
            return
        for item in extract_media(original).values():
            key = item["key"]
            if self.bag.items.get(key, {}).get("kind") != item["kind"] or original not in item["urls"]:
                continue
            self.bag.add(key, item["kind"], original, item["ext"], stamp)
            self.bag.add(key, item["kind"], wayback_url("https://web.archive.org", stamp, "id_", original))


def parse_snapshot(body: bytes, sid: str, kind: str, include_profile: bool = False, thumbs: bool = True,
                   *, page_out: list | None = None) -> dict:
    """Recover one tweet. Optionally return unfiltered thread entries in page_out."""
    text, payload_kind = _snapshot_text(body, kind)
    info = {"text": None, "created_at": None, "user": None, "name": None, "lang": None, "stats": {}}
    bag = MediaBag()
    page = _page_tweets(text, payload_kind, include_profile, thumbs)
    if page_out is not None:
        page_out.extend(page.values())
    if sid in page:
        _merge_fields(info, page[sid])
        bag = page[sid]["media"]
        if bag and kind == "html" and payload_kind == "json":
            try:
                _ViewerSources(bag).feed(body.decode("utf-8", "replace"))
            except (ValueError, AssertionError):
                pass  # Malformed viewer markup must not invalidate the API payload.

    # Unstructured media can belong to another tweet in the thread.
    fallback = payload_kind == kind and (not page or (len(page) == 1 and sid in page))
    if fallback and kind == "html":
        link = parse_status(metas(text).get("og:url", ""))
        fallback = (not link or link[1] == sid) and not _MOBILE_TABLE.search(text)
    if fallback:
        if kind == "html":
            text = text.split("QuoteTweet", 1)[0]
            _merge_fields(info, parse_tweet_html(text, sid))
        if not page.get(sid, {}).get("scoped_attachments"):
            bag.merge(extract_media(text, include_profile, thumbs))

    if not info.get("created_at"):
        d = snowflake_datetime(sid)
        if d:
            info["created_at"] = d.isoformat(timespec="seconds")
    info["media"] = bag
    info["useful"] = bool(info.get("text") or info.get("repost")) or any(
        item["kind"] not in ("avatar", "banner") for item in bag.items.values())
    return info


_EXCLUDED_PROFILE_SEGMENTS = {
    "status", "statuses", "likes", "followers", "following", "lists", "moments", "photo", "header_photo",
    "followers_you_follow", "verified_followers", "following_you", "communities", "topics",
}


def is_profile_page(original: str, user: str) -> bool:
    m = re.match(r"^(?:https?://)?(?:www\.|mobile\.|m\.)?(?:twitter|x)\.com(?::\d+)?/(?:#!/)?([^/?#]+)(/[^?#]*)?", original, re.I)
    if not m or m.group(1).lower() != user.lower():
        return False
    rest = [s for s in (m.group(2) or "").split("/") if s]
    return not rest or rest[0].lower() not in _EXCLUDED_PROFILE_SEGMENTS


def _iter_tweet_nodes(obj):
    yield from _v2_tweets(obj)
    fields = ("full_text", "text", "extended_entities", "mediaDetails", "photos", "video")

    def has_content(node):
        return any(k in node for k in fields) or bool(_dig(node, "entities", "media"))

    stack = [obj]
    for _ in range(1_000_000):
        if not stack:
            return
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(value for value in node if isinstance(value, (dict, list)))
            continue
        if not isinstance(node, dict):
            continue
        legacy = node.get("legacy")
        if node.get("rest_id") and isinstance(legacy, dict) and (has_content(legacy) or "note_tweet" in node):
            yield str(node["rest_id"]), _legacy_tweet(node, graphql=True)
            stack.extend(value for key, value in node.items() if key != "legacy" and isinstance(value, (dict, list)))
            continue
        sid = node.get("id_str") or node.get("id")
        if sid and "author_id" not in node and "attachments" not in node and has_content(node):
            yield str(sid), _legacy_tweet(node)
        stack.extend(value for value in node.values() if isinstance(value, (dict, list)))


def _attr(tag: str, name: str):
    m = re.search(r"""\b%s=(["'])(.*?)\1""" % re.escape(name), tag)
    return htmlmod.unescape(m.group(2)) if m else None


def _mobile_status(block, sid):
    # A reply may link to several authors. Prefer its permalink.
    links, permalinks = {}, {}
    for attr, double, single in _REF_ATTR.findall(block):
        match = _REF_STATUS.match(htmlmod.unescape(double or single).strip())
        if not match or (sid and match[2] != sid):
            continue
        dest = permalinks if attr.lower() == "data-permalink-path" else links
        dest[match[1].lower(), match[2]] = match.groups()
    candidates = permalinks or links
    return next(iter(candidates.values())) if len(candidates) == 1 else (None, sid)


def _page_tweets(text: str, kind: str, include_profile: bool, thumbs: bool) -> dict:
    # Merge duplicates before filtering because only one copy may name the author.
    out = {}

    def put(sid, info, media_text):
        cur = out.setdefault(sid, {"sid": sid, "user": None, "name": None, "text": None, "created_at": None})
        if not _merge_fields(cur, info):
            return
        if info.get("scoped_attachments"):
            cur["scoped_attachments"] = True
        bag = extract_media(media_text, include_profile, thumbs)
        for video_id in info.get("video_ids", ()):
            bag.add("video:" + video_id, "video", None, "mp4")
        if "media" in cur:
            cur["media"].merge(bag)
        else:
            cur["media"] = bag

    def read_json(doc):
        for sid, info in _iter_tweet_nodes(doc):
            put(sid, info, " ".join(info["media_urls"]))

    if kind == "json":
        read_json(_load_json(text))
    elif kind == "html":
        scripts = r"""<script\b[^>]*(?:type=["']application/(?:ld\+)?json["']|id=["']__NEXT_DATA__["'])[^>]*>(.*?)</script>"""
        for match in re.finditer(scripts, text, re.S | re.I):
            read_json(_load_json(match.group(1)))

        starts = list(re.finditer(r"""<(?:div|li)\b[^>]*\bdata-tweet-id=["'](\d+)["'][^>]*>""", text))
        for i, m in enumerate(starts):
            tag, sid = m.group(0), m.group(1)
            end = starts[i + 1].start() if i + 1 < len(starts) else m.end() + 80_000
            block = text[m.start():end].split("QuoteTweet", 1)[0].split("<script", 1)[0]
            info = parse_tweet_html(block, sid, isolated=True)
            info["name"] = _attr(tag, "data-name") or info["name"]
            info["user"] = _attr(tag, "data-screen-name") or info["user"]
            put(sid, info, block)

        tables = list(_MOBILE_TABLE.finditer(text))
        if not tables and not starts:
            tables = list(re.finditer(r'<div class="tweet-text"[^>]*data-id="\d+"[^>]*>', text))
        for i, m in enumerate(tables):
            end = tables[i + 1].start() if i + 1 < len(tables) else m.end() + 40_000
            block = text[m.start():end].split("QuoteTweet", 1)[0].split("<script", 1)[0]
            tm = re.search(r'<div class="tweet-text"[^>]*data-id="(\d+)"[^>]*>(.*?)</div>\s*</div>', block, re.S)
            user, sid = _mobile_status(block, tm.group(1) if tm else None)
            if sid:
                put(sid, {"text": clean_html(tm.group(2)) if tm else None, "user": user}, block)
    for sid, tweet in out.items():
        if not tweet["created_at"]:
            d = snowflake_datetime(sid)
            tweet["created_at"] = d.isoformat(timespec="seconds") if d else None
    return out


def extract_page_tweets(body: bytes, kind: str, authors=None, include_profile: bool = False,
                        thumbs: bool = True) -> list[dict]:
    authors = {a.lower().lstrip("@") for a in authors or () if a}
    text, kind = _snapshot_text(body, kind)
    page = _page_tweets(text, kind, include_profile, thumbs)
    return [tweet for tweet in page.values() if not authors or (tweet["user"] or "").lower() in authors]


# A status URL inside another site's query string is not a permalink.
_REF_STATUS = re.compile(
    r"(?:(?:(?:https?:)?//(?:web\.)?archive\.org)?/web/\d{1,14}(?:[a-z]{2}_)?/)?"
    r"(?:(?:(?:https?:)?//)?(?:mobile\.|www\.|m\.)?(?:twitter|x)\.com)?/"
    r"(?:#!/)?([a-z0-9_]{1,30})/status(?:es)?/([0-9]{6,25})(?=[/?#]|$)", re.I | re.ASCII,
)
_REF_ATTR = re.compile(
    r"""\s(href|data-(?:tweet-id|expanded-url|permalink-path|url))\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I,
)


def referenced_tweets(body: bytes, kind: str, authors: set) -> dict[str, str]:
    wanted = {a.lower().lstrip("@") for a in authors or () if a}
    if not wanted or kind not in ("html", "json"):
        return {}
    found, skip = {}, set()

    def add(user, sid):
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,30}", user):
            return
        if user.lower() in ("i", "web", "statuses") or not re.fullmatch(r"[0-9]{6,25}", sid):
            return
        if found.setdefault(sid, user).lower() != user.lower():
            skip.add(sid)  # conflicting handles, even if just one is requested

    def link(value):
        if not isinstance(value, str):
            return
        match = _REF_STATUS.match(value.strip())
        if match:
            add(*match.groups())

    text, kind = _snapshot_text(body, kind)
    if kind == "html":
        for attr, double, single in _REF_ATTR.findall(text):
            value = htmlmod.unescape(double or single)
            if attr.lower() == "data-tweet-id":
                skip.add(value)
            else:
                link(value)
    else:
        stack = [_load_json(text)]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            if "author_id" in node or "user" in node:
                skip.add(str(node.get("id_str") or node.get("id")))
            user = node.get("username") or node.get("screen_name")
            if "pinned_tweet_id" in node:
                add(user, str(node["pinned_tweet_id"]))
            pins = node.get("pinned_tweet_ids_str")
            if isinstance(pins, list):
                for sid in pins:
                    add(user, str(sid))
            for key, value in node.items():
                if isinstance(value, (dict, list)):
                    stack.append(value)
                elif key in ("url", "expanded_url", "unwound_url", "expanded", "permalink_url"):
                    link(value)
    return {sid: user for sid, user in found.items() if sid not in skip and user.lower() in wanted}
