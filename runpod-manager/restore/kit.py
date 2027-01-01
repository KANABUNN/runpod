"""永続領域に置いた、復元用の一式を読む。

読むだけで、書き込み、ロック、名前の変更、権限の変更をしない。Runpod の Global Volume では
ロックと不可分な名前の変更が使えず、読み取りや一覧の取得は回数で課金されるため、
`models/` の中は調べず、ファイルの一覧を取るのも `releases/` の直下だけにする。

    <永続領域>/
      models/                 モデル。復元処理は中を見ない
      setup/
        volume.json           この保存先の識別番号
        restore.sh            Podの起動時に呼ぶ入口
        releases/<版>/        1つの版。checksums.txt を最後に書くので、あれば準備が完了している
        settings/             利用者の設定
"""

import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import FORMAT, problems

SETUP = "setup"
MODELS = "models"
VOLUME = "volume.json"
RELEASES = "releases"
SETTINGS = "settings"
MANIFEST = "manifest.json"
CHECKSUMS = "checksums.txt"
RESTORER = "restore.pyz"

# 1つの環境に必要な部品。どれが欠けても復元しない
PARTS = ("restorer", "manager", "japanese", "python", "packages")
# 管理画面の種類。一覧表に書いていない版（0.3.1まで）には、デモしかない
DEMO = "demo"
GEMMA = "gemma"
MODE_LABELS = {DEMO: "デモ・実機未接続", GEMMA: "実モデル用"}

VOLUME_ID = re.compile(r"[0-9A-Za-z_-]{4,64}")
RELEASE_NAME = re.compile(r"\d{4}-[0-9A-Za-z][0-9A-Za-z.+-]{0,40}")
_FILE_NAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]*")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MODE = re.compile(r"[a-z][a-z0-9-]{0,20}")
_ROW = re.compile(r"([0-9a-f]{64})  (\S+)")
_END = re.compile(r"# end (\d+)")
# これより大きい一覧表は、壊れているとみなす
_MAX_TEXT_BYTES = 16 * 1024 * 1024
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class File:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Part:
    id: str
    file: str
    # 使える環境。どの環境でも使えるなら None
    target: str | None
    size: int
    sha256: str
    # 中に入っているファイル。Python本体だけは、書庫全体のハッシュ値で確かめるため空
    files: tuple[File, ...]


@dataclass(frozen=True)
class Target:
    label: str
    glibc: tuple[int, ...] | None
    # 復元に必要な容量の見込みと、いちばん長いファイル名（版のフォルダーから数えた文字数）
    needed_bytes: int
    longest_path: int


@dataclass(frozen=True)
class Manifest:
    release: str
    content: str
    created_at: str
    components: tuple[tuple[str, str], ...]
    targets: dict[str, Target]
    parts: tuple[Part, ...]
    # この版の管理画面で選べる種類
    modes: tuple[str, ...] = (DEMO,)

    def parts_for(self, target: str) -> list[Part]:
        return [p for p in self.parts if p.target in (None, target)]


@dataclass(frozen=True)
class Release:
    name: str
    folder: Path
    # 準備が途中で止まっていれば None
    checksums: dict[str, str] | None


# --- ハッシュ値の一覧（checksums.txt） ------------------------------------


def write_checksums(release: str, checksums: dict[str, str]) -> str:
    """`sha256sum -c checksums.txt` で確かめられる形。最後の行まであれば、書き終えている。"""
    rows = [f"{value}  {name}" for name, value in sorted(checksums.items())]
    return "\n".join([f"# {release}", *rows, f"# end {len(rows)}"]) + "\n"


def read_checksums(text: str) -> dict[str, str] | None:
    """途中で切れている、または形が崩れていれば None。"""
    lines = text.splitlines()
    if not text.endswith("\n") or not lines or not (end := _END.fullmatch(lines[-1])):
        return None
    found: dict[str, str] = {}
    for line in lines[:-1]:
        if line.startswith("#"):
            continue
        if not (row := _ROW.fullmatch(line)):
            return None
        found[row.group(2)] = row.group(1)
    return found if len(found) == int(end.group(1)) else None


# --- 一覧表（manifest.json） ----------------------------------------------


class _Invalid(ValueError):
    pass


def _as(kind: type, value: Any, name: str) -> Any:
    # True は数としても扱われるため、数を求めるときは除く
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise _Invalid(name)
    return value


def _count(value: Any, name: str) -> int:
    if _as(int, value, name) < 0:
        raise _Invalid(name)
    return value


def _match(pattern: re.Pattern[str], value: Any, name: str) -> str:
    if not pattern.fullmatch(_as(str, value, name)):
        raise _Invalid(name)
    return value


def is_inside(path: str) -> bool:
    """展開先の外を指さない、`/` 区切りの相対パスか。"""
    return not set(path) & set('\\:\0') and all(p not in ("", ".", "..") for p in path.split("/"))


def _file(value: Any) -> File:
    row = _as(dict, value, "files")
    path = _as(str, row.get("path"), "files.path")
    if not is_inside(path):
        raise _Invalid("files.path")
    return File(path, _count(row.get("size"), "files.size"), _match(_SHA256, row.get("sha256"), "files.sha256"))


def _part(value: Any) -> Part:
    row = _as(dict, value, "parts")
    target = row.get("target")
    return Part(
        id=_as(str, row.get("id"), "parts.id"),
        file=_match(_FILE_NAME, row.get("file"), "parts.file"),
        target=None if target is None else _as(str, target, "parts.target"),
        size=_count(row.get("size"), "parts.size"),
        sha256=_match(_SHA256, row.get("sha256"), "parts.sha256"),
        files=tuple(_file(item) for item in _as(list, row.get("files"), "parts.files")),
    )


def _target(value: Any) -> Target:
    row = _as(dict, value, "targets")
    glibc = row.get("glibc")
    return Target(
        label=_as(str, row.get("label"), "targets.label"),
        glibc=None if glibc is None else tuple(int(n) for n in _as(str, glibc, "targets.glibc").split(".")),
        needed_bytes=_count(row.get("needed_bytes"), "targets.needed_bytes"),
        longest_path=_count(row.get("longest_path"), "targets.longest_path"),
    )


def read_manifest(release: str, data: bytes) -> Manifest:
    """決めた形と違うところが1つでもあれば、使わない。"""
    try:
        row = _as(dict, json.loads(data), "全体")
        if (found := _count(row.get("format"), "format")) != FORMAT:
            raise problems.format_unknown(release, found, FORMAT)
        if row.get("release") != release:
            raise _Invalid("release")
        manifest = Manifest(
            release=release,
            content=_match(_SHA256, row.get("content"), "content"),
            created_at=_as(str, row.get("created_at"), "created_at"),
            components=tuple(
                (_as(str, c.get("name"), "components.name"), _as(str, c.get("version"), "components.version"))
                for c in _as(list, row.get("components"), "components")
            ),
            targets={k: _target(v) for k, v in _as(dict, row.get("targets"), "targets").items()},
            parts=tuple(_part(item) for item in _as(list, row.get("parts"), "parts")),
            modes=tuple(_match(_MODE, mode, "modes") for mode in _as(list, row.get("modes", [DEMO]), "modes")),
        )
        if any(part.target not in (None, *manifest.targets) for part in manifest.parts):
            raise _Invalid("parts.target")
        return manifest
    except _Invalid as error:
        raise problems.list_broken(release, f"{MANIFEST} の {error} を読み取れません") from None
    # JSONとして読めない、文字化け、深すぎる入れ子、数でない版
    except (ValueError, RecursionError, AttributeError) as error:
        raise problems.list_broken(release, f"{MANIFEST} を読み取れません", problems.original(error)) from None


# --- 復元用の一式 ---------------------------------------------------------


@contextmanager
def reading(path: Path) -> Iterator[None]:
    """「ない」以外の理由で読めないときは、読み取れないことを伝える。"""
    try:
        yield
    except FileNotFoundError:
        raise
    except OSError as error:
        raise problems.source_unreadable(path, error) from None


def read_small(path: Path) -> bytes | None:
    """小さなファイルを読む。なければ None。"""
    try:
        with reading(path), path.open("rb") as file:
            return file.read(_MAX_TEXT_BYTES)
    except FileNotFoundError:
        return None


def read_part(release: Release, part: Part) -> Iterator[bytes]:
    """配布物を少しずつ読む。読み取りの失敗を、書き込む側の失敗と取り違えないよう、ここで伝える。"""
    path = release.folder / part.file
    try:
        with reading(path), path.open("rb") as file:
            while chunk := file.read(_CHUNK):
                yield chunk
    except FileNotFoundError:
        raise problems.part_missing(release.name, part.file) from None


class Digest:
    """読みながら大きさとハッシュ値を数え、一覧表と照合する。"""

    def __init__(self, release: Release, part: Part) -> None:
        self._release = release
        self._part = part
        self._sha256 = hashlib.sha256()
        self._size = 0

    def add(self, chunk: bytes) -> None:
        self._sha256.update(chunk)
        self._size += len(chunk)

    def check(self) -> None:
        if self._size != self._part.size:
            detail = f"大きさが {self._size:,} バイトで、正しくは {self._part.size:,} バイト"
        elif self._sha256.hexdigest() != self._part.sha256:
            detail = "大きさは同じで、中身のハッシュ値が違います"
        else:
            return
        raise problems.part_broken(self._release.name, self._part.file, detail)


class Kit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.setup = root / SETUP
        self.models = root / MODELS
        self.releases_folder = self.setup / RELEASES
        self.settings = self.setup / SETTINGS

    # --- 点検 ---------------------------------------------------------

    def look(self) -> None:
        """場所そのものを確かめる。ない、フォルダーではない、空、読めないを区別する。"""
        try:
            with reading(self.root):
                if not stat.S_ISDIR(os.stat(self.root).st_mode):
                    raise problems.source_not_folder(self.root)
                with os.scandir(self.root) as entries:
                    empty = next(entries, None) is None
        except FileNotFoundError:
            raise problems.source_missing(self.root) from None
        if empty:
            raise problems.source_empty(self.root)

    def check_identity(self, expected: str) -> None:
        """目印の識別番号が、指定された番号と同じか。"""
        path = self.setup / VOLUME
        data = read_small(path)
        if data is None:
            raise problems.not_a_setup(self.root)
        try:
            found = json.loads(data)["volume_id"]
            if not VOLUME_ID.fullmatch(found):
                raise ValueError(found)
        except (ValueError, LookupError, TypeError, RecursionError) as error:
            raise problems.volume_id_broken(path, problems.original(error)) from None
        if found != expected:
            raise problems.volume_id_mismatch(self.root, expected, found)

    def releases(self) -> list[Release]:
        """新しい順。準備が途中の版も、途中だと分かる形で含める。"""
        try:
            with reading(self.releases_folder), os.scandir(self.releases_folder) as entries:
                names = sorted((e.name for e in entries if RELEASE_NAME.fullmatch(e.name)), reverse=True)
        except FileNotFoundError:
            return []
        found = []
        for name in names:
            data = read_small(self.releases_folder / name / CHECKSUMS)
            text = None if data is None else data.decode("utf-8", errors="replace")
            checksums = None if text is None else read_checksums(text)
            found.append(Release(name, self.releases_folder / name, checksums))
        return found

    def choose(self, name: str | None) -> tuple[Release, list[str]]:
        """使う版と、それより新しいのに準備が途中のため使わない版。"""
        releases = self.releases()
        ready = [r for r in releases if r.checksums is not None]
        if name is not None:
            chosen = next((r for r in releases if r.name == name), None)
            if chosen is None:
                raise problems.release_not_found(name, [r.name for r in ready])
            if chosen.checksums is None:
                raise problems.release_unfinished(name)
            return chosen, []
        if not ready:
            raise problems.no_release(self.releases_folder, [r.name for r in releases])
        return ready[0], [r.name for r in releases if r.name > ready[0].name]

    def manifest(self, release: Release) -> Manifest:
        assert release.checksums is not None
        data = read_small(release.folder / MANIFEST)
        if data is None:
            raise problems.part_missing(release.name, MANIFEST)
        if hashlib.sha256(data).hexdigest() != release.checksums.get(MANIFEST):
            raise problems.list_broken(release.name, f"{MANIFEST} がハッシュ値と一致しません")
        manifest = read_manifest(release.name, data)
        for part in manifest.parts:
            if release.checksums.get(part.file) != part.sha256:
                raise problems.list_broken(release.name, f"{part.file} のハッシュ値が、2つの一覧で違います")
        return manifest

    def check_parts(self, release: Release, parts: list[Part]) -> None:
        """有無と大きさだけを先に確かめる。中身は、取り込むときに1度だけ読んで照合する。"""
        for part in parts:
            path = release.folder / part.file
            try:
                with reading(path):
                    found = os.stat(path).st_size
            except FileNotFoundError:
                raise problems.part_missing(release.name, part.file) from None
            if found != part.size:
                detail = f"大きさが {found:,} バイトで、正しくは {part.size:,} バイト"
                raise problems.part_broken(release.name, part.file, detail)
