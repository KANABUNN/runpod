"""JupyterLabの設定の控え。

JupyterLabの設定は一時領域にあり、Podを停止すると消える。利用者が頼んだとき（save-settings）だけ、
永続領域へ控える。前の控えは上書きせず、番号を増やした新しいフォルダーに書く。
"""

import hashlib
import re
from pathlib import Path

from . import problems, store
from .area import Area, remove
from .kit import CHECKSUMS, Kit, is_inside, read_checksums, read_small, reading

_SUFFIX = ".jupyterlab-settings"
_NUMBER = re.compile(r"\d{4}")


def _live(area: Area) -> Path:
    return area.jupyter / "settings"


def _copies(kit: Kit) -> Path:
    return kit.settings / "jupyterlab"


def _numbers(kit: Kit) -> list[str]:
    """控えの番号。新しい順。"""
    folder = _copies(kit)
    try:
        with reading(folder):
            return sorted((p.name for p in folder.iterdir() if _NUMBER.fullmatch(p.name)), reverse=True)
    except FileNotFoundError:
        return []


def _latest(kit: Kit) -> tuple[str, dict[str, bytes]] | None:
    """最後まで書き終えていて、中身も一致する、いちばん新しい控え。"""
    for number in _numbers(kit):
        folder = _copies(kit) / number
        text = read_small(folder / CHECKSUMS)
        checksums = read_checksums(text.decode("utf-8", errors="replace")) if text else None
        if checksums is None or not all(is_inside(name) for name in checksums):
            continue
        files = {name: read_small(folder / name) for name in checksums}
        if all(data is not None and hashlib.sha256(data).hexdigest() == checksums[name] for name, data in files.items()):
            return number, files
    return None


def load(kit: Kit, area: Area) -> str | None:
    """作り直した一時領域に、控えてある設定を戻す。すでに設定の場所があれば、何もしない。"""
    folder = _live(area)
    if folder.exists():
        return None
    latest = _latest(kit)
    # 途中で止まったときに半端な設定が残らないよう、書き終えてから名前を付ける
    draft = area.work / "settings"
    remove(draft)
    draft.mkdir()
    for name, data in (latest[1] if latest else {}).items():
        path = draft / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    draft.replace(folder)
    return latest[0] if latest else None


def save(kit: Kit, area: Area) -> tuple[str | None, int]:
    """いまの設定を控える。書いた控えの番号（変わっていなければ None）と、設定のファイルの数を返す。"""
    folder = _live(area)
    files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob(f"*{_SUFFIX}"))}
    latest = _latest(kit)
    if files == (latest[1] if latest else {}):
        return None, len(files)
    copies = _copies(kit)
    numbers = _numbers(kit)
    number = f"{int(numbers[0]) + 1 if numbers else 1:04d}"
    try:
        # 1つ上のフォルダーは作らない。ボリュームが外れたあとの、同じ名前の空の場所に書かないため
        copies.mkdir(exist_ok=True)
        store.write_folder(copies / number, files)
    except OSError as error:
        raise problems.settings_not_saved(copies / number, "書き込めません", problems.original(error)) from None
    return number, len(files)
