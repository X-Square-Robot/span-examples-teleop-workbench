"""Shared primitives for portable JSON metadata."""
from datetime import datetime
import json
import os
import uuid


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def atomic_json(path, value):
    temp = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    try:
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


MAX_MARKER_NOTE_LENGTH = 99


def marker_note(value):
    if not isinstance(value, str) or len(value) > MAX_MARKER_NOTE_LENGTH:
        raise ValueError("标记备注最多可填写 99 个字符。")
    return value
