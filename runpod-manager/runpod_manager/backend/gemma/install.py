"""推論サーバーの配布物を、一時領域へ展開する。

永続領域の「確かめ終えた記録」があっても、動かす前に、配布物そのもののハッシュ値をもう一度確かめる。
確かめるのは、展開に使う写しの方。確かめた後に、元のファイルが変わっても影響しない。

モデルは一時領域へ写さない。約33.84 GB の二重コピーを避け、永続領域から直接読み込ませる。
"""

import hashlib
import json
import shutil
import tarfile
from collections.abc import Callable
from pathlib import Path

from model_lock import Gap, Lock, LockedFile

from .problems import Trouble, mib

PROGRAM = "llama-server"
# 展開し終えた記録。最後に置く
_MARK = "unpacked.json"
_BLOCK = 4 * 1024 * 1024
# 写しと展開後の大きさを合わせて、配布物の何倍を見込むか。CUDAのライブラリは2倍ほどに展開される
_SPACE_FACTOR = 4


def gap_trouble(what: str, gap: Gap) -> Trouble:
    """`what` は "model" か "server"。"""
    facts = {"kind": gap.kind, "name": gap.name, "found": gap.found, "wanted": gap.wanted}
    return Trouble("FILES", what=what, **facts)


def folder_of(lock: Lock, work: Path) -> Path:
    """展開先。版が違えばフォルダーも違う。"""
    return work / "server" / lock.server.revision


def is_unpacked(lock: Lock, work: Path) -> bool:
    folder = folder_of(lock, work)
    try:
        return json.loads((folder / _MARK).read_bytes()) == lock.server.record() and (
            folder / PROGRAM
        ).is_file()
    except (OSError, ValueError):
        return False


def unpack(lock: Lock, models: Path, work: Path, check: Callable[[], None]) -> None:
    """展開する。`check` は、やめるよう言われていれば例外を出す。"""
    folder, source = folder_of(lock, work), lock.server.folder(models)
    try:
        work.mkdir(parents=True, exist_ok=True)
        needed, free = lock.server.bytes * _SPACE_FACTOR, shutil.disk_usage(work).free
        if free < needed:
            raise Trouble("SPACE", needed_mib=mib(needed), free_mib=free // (1024 * 1024))
        # 途中で止まった前回の残り。記録がないので使わない
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        for file in lock.server.files:
            copy = folder / f".{file.name}"
            _copy(source / file.name, copy, file, check)
            _extract(copy, folder, check)
            copy.unlink()
        program = folder / PROGRAM
        program.chmod(0o755)
        (folder / _MARK).write_text(json.dumps(lock.server.record()), encoding="utf-8")
    except (OSError, tarfile.TarError, EOFError) as error:
        # 場所の名前だけでなく、種類も残す。中身は出さない
        raise Trouble("UNPACK", f"{type(error).__name__}: {error}") from None


def _copy(source: Path, target: Path, wanted: LockedFile, check: Callable[[], None]) -> None:
    """写しながらハッシュ値を求める。違っていれば、展開しない。"""
    digest, size = hashlib.sha256(), 0
    with source.open("rb") as reader, target.open("xb") as writer:
        while chunk := reader.read(_BLOCK):
            check()
            digest.update(chunk)
            size += writer.write(chunk)
            if size > wanted.bytes:
                break
    if size != wanted.bytes or digest.hexdigest() != wanted.sha256:
        raise gap_trouble("server", Gap("broken", wanted.name))


def _extract(archive: Path, folder: Path, check: Callable[[], None]) -> None:
    """先頭のフォルダー名を外し、実行ファイルとライブラリを1つの場所にまとめる。"""
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            check()
            inner = member.name.removeprefix("./").partition("/")[2]
            if inner and not member.isdir():
                # data の決まりは、外への書き込み、外を指すリンク、特別なファイルを断る
                tar.extract(member.replace(name=inner, deep=False), folder, filter="data")
