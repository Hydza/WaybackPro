from __future__ import annotations

import json
import os
import sys
from pathlib import Path

LANGS = ("en", "es")
_catalog = json.loads((Path(__file__).with_name("assets") / "es.json").read_text(encoding="utf-8"))
LANGUAGE_SWITCH = _catalog["language_switch"]
ARGPARSE_ES = _catalog["argparse"]
ES = _catalog["messages"]
_lang = "en"


def normalize(code: str | None) -> str | None:
    c = (code or "").strip().lower()
    if c.startswith(("es", "spanish")):
        return "es"
    if c.startswith("en"):
        return "en"
    return None


def _windows_ui_language() -> str | None:
    try:
        import ctypes
        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
    except (ImportError, AttributeError, OSError):
        return None
    return "es" if (langid & 0x3FF) == 0x0A else "en"  # 0x0A = LANG_SPANISH (any country)


def detect() -> str:
    explicit = normalize(os.environ.get("WAYBACK_LANG"))
    if explicit:
        return explicit
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = os.environ.get(var)
        if value:
            found = normalize(value.split(":")[0])
            if found:
                return found
    if sys.platform == "win32":
        return _windows_ui_language() or "en"
    return "en"


def set_lang(code: str | None) -> str:
    global _lang
    _lang = normalize(code) or "en"
    return _lang


def get_lang() -> str:
    return _lang


def translate_argparse() -> None:
    import argparse
    argparse._ = lambda s: ARGPARSE_ES.get(s, s) if _lang == "es" else s  # type: ignore[attr-defined]


class Translation(str):
    # The console uses localized text, while run.log stays in English.
    def __new__(cls, text, english):
        message = super().__new__(cls, text)
        message.english = english
        return message


def error_text(error: BaseException) -> str:
    if len(error.args) == 1 and isinstance(error.args[0], Translation):
        return error.args[0]
    return str(error)


def english(value):
    if isinstance(value, BaseException):
        value = error_text(value)
    return value.english if isinstance(value, Translation) else value


def t(msg: str, **kw) -> str:
    if _lang == "en":
        return msg.format(**kw) if kw else msg
    local = ES.get(msg, msg)
    if not kw:
        return Translation(local, msg)
    fields = {key: english(value) for key, value in kw.items()}
    return Translation(local.format(**kw), msg.format(**fields))


def join_messages(*parts, sep=""):
    text = sep.join(parts)
    if _lang == "en":
        return text
    return Translation(text, sep.join(map(english, parts)))
