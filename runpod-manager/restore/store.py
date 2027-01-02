"""永続領域へ書くときの、ただ1つの方法。

永続領域では、ファイルロック、不可分な名前の変更、実行権限の変更を使えない。そのため、
前のものを上書きせずに新しいフォルダーへ書き、書いたものを読み直して照合し、最後に
checksums.txt を置く。どこで止まっても、前のフォルダーはそのまま使える。
"""

import errno
import hashlib
import io
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import BinaryIO

from .kit import CHECKSUMS, write_checksums

_CHUNK = 1024 * 1024

Source = bytes | Path


class NotWritten(OSError):
    """書いたものを読み直したら、元の内容と違っていた。"""


def _open(source: Source) -> BinaryIO:
    return io.BytesIO(source) if isinstance(source, bytes) else source.open("rb")


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def write_file(path: Path, source: Source) -> str:
    """書いてから読み直し、同じ内容だと確かめたハッシュ値を返す。"""
    digest = hashlib.sha256()
    with _open(source) as reader, path.open("wb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            writer.write(chunk)
    if sha256(path) != digest.hexdigest():
        raise NotWritten(f"{path.name} を書いた後に読み直すと、内容が違っています")
    return digest.hexdigest()


def sync(number: int) -> None:
    """保存先まで届かせる。受け付けない保存先では、閉じたときに届く。"""
    try:
        os.fsync(number)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise


def drop_cache(path: Path) -> None:
    """書いたばかりの内容を、このPodのメモリーからではなく、保存先から読み直せるようにする。"""
    if advise := getattr(os, "posix_fadvise", None):
        try:
            with path.open("rb") as file:
                advise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass


def add_file(path: Path, source: Path) -> str:
    """まだない名前で写し、保存先まで届かせる。元のハッシュ値を返す。読み直して確かめるのは、呼んだ側で行う。"""
    digest = hashlib.sha256()
    with source.open("rb") as reader, path.open("xb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            writer.write(chunk)
        writer.flush()
        sync(writer.fileno())
    return digest.hexdigest()


def write_folder(
    folder: Path, files: Mapping[str, Source], written: Callable[[str], None] = lambda name: None
) -> dict[str, str]:
    """新しいフォルダーに一式を書く。最後に checksums.txt を置くまでは、準備中とみなされる。"""
    folder.mkdir()
    checksums = {}
    for name, source in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        checksums[name] = write_file(path, source)
        written(name)
    write_file(folder / CHECKSUMS, write_checksums(folder.name, checksums).encode())
    return checksums
