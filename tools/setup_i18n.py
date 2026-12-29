"""Language selection for the installer and device wizard."""

import os
import re
import sys
from tempfile import NamedTemporaryFile

LANGUAGES = ("en", "zh")
_language = "en"


def tr(en, zh):
    return zh if _language == "zh" else en


def system_language():
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(key)
        if value:
            return "zh" if re.match(r"zh(?:[_.-]|$)", value, re.IGNORECASE) else "en"
    if sys.platform == "win32":
        import locale

        if (locale.getlocale()[0] or "").lower().startswith(("zh", "chinese")):
            return "zh"
    return "en"


def saved_language_with_revision(root):
    """Read both values from the same file, even during an atomic replacement."""
    try:
        with (root / ".local/setup-language").open(encoding="utf-8") as stream:
            value = stream.read().strip()
            if value in LANGUAGES:
                return value, str(os.fstat(stream.fileno()).st_mtime_ns)
    except (OSError, UnicodeError):
        pass
    return None, None


def saved_language(root):
    return saved_language_with_revision(root)[0]


def use_language(root, override):
    global _language
    _language = override or saved_language(root) or system_language()


def configure_language(root, override):
    """Ask once across setup commands, without consuming piped device selections."""
    global _language
    saved = saved_language(root)
    _language = override or saved or system_language()
    if override is None:
        if saved or not sys.stdin.isatty():
            return
        default = LANGUAGES.index(_language) + 1
        print("Select language / 选择语言\n  1. English\n  2. 简体中文")
        while True:
            answer = input(f"Select an option / 请选择 [{default}]: ").strip() or str(default)
            if answer in ("1", "2"):
                _language = LANGUAGES[int(answer) - 1]
                print()
                break
            print("Enter 1 or 2 / 请输入 1 或 2")
    path = root / ".local/setup-language"
    path.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete_on_close=False, encoding="utf-8") as stream:
        stream.write(_language + "\n")
        stream.close()
        os.replace(stream.name, path)
