"""永続領域への置き方。この準備の処理で、永続領域に書くのは、このファイルだけ。

永続領域では、ファイルロック、不可分な名前の変更、実行権限の変更を使えない。そのため、版ごとの
フォルダーに、決めた名前で直接書く。全部を読み直して確かめてから、最後に記録（verified.json）を置く。
記録がないものは、どこまで進んでいても、完成したものとは扱わない。

どこで止まっても、確かめ終えたほかの版には触れない。途中まで受け取ったファイルは、次に実行したとき、
置いてある分を読んで確かめてから、続きを受け取る。
"""

import errno
import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from model_lock import RECORD, Bundle, LockedFile, inspect
from restore import store
from restore.problems import is_disk_full

from . import problems
from .source import Interrupted, Source

_CHUNK = 1024 * 1024
# 進み具合を表示する間隔（秒）
_EVERY = 10
# 切れたときに、つなぎ直すまで待つ秒数。1バイトも進まないまま使い切ったら、止まる
_WAITS = (1, 3, 10, 30, 60)

Say = Callable[[str], None]


@dataclass(frozen=True)
class Taken:
    """かかった時間。受け取りと、永続領域からの読み直しは、別の時間として残す。"""

    received_bytes: int = 0
    received_seconds: float = 0.0
    read_bytes: int = 0
    read_seconds: float = 0.0

    def __add__(self, other: "Taken") -> "Taken":
        return Taken(
            self.received_bytes + other.received_bytes,
            self.received_seconds + other.received_seconds,
            self.read_bytes + other.read_bytes,
            self.read_seconds + other.read_seconds,
        )


def speed(count: int, seconds: float) -> str:
    return f"{seconds:,.0f}秒、毎秒 {count / 1e6 / seconds:,.0f} MB" if seconds >= 0.5 else "1秒未満"


class _Meter:
    """長くかかる処理の進み具合を、決めた間隔で1行ずつ出す。"""

    def __init__(self, say: Say, verb: str, total: int) -> None:
        self._say, self._verb, self._total = say, verb, total
        self._started = self._shown = time.monotonic()
        self.moved = 0

    def moved_to(self, position: int, count: int) -> None:
        self.moved += count
        now = time.monotonic()
        if now - self._shown < _EVERY:
            return
        self._shown = now
        rate = self.moved / (now - self._started)
        self._say(
            f"    {self._verb}　{position / 1e9:,.2f} / {self._total / 1e9:,.2f} GB（{position * 100 // self._total}%）"
            f"、毎秒 {rate / 1e6:,.0f} MB、残り約 {(self._total - position) / rate / 60:,.0f}分"
        )

    @property
    def seconds(self) -> float:
        return time.monotonic() - self._started


def size_of(path: Path) -> int:
    """いま置いてある大きさ。なければ 0。"""
    try:
        return os.stat(path).st_size
    except FileNotFoundError:
        return 0
    except OSError as error:
        raise problems.cannot_read(path, error) from None


def left(bundle: Bundle, models: Path) -> int:
    """これから受け取る量の見込み。"""
    folder = bundle.folder(models)
    sizes = ((size_of(folder / file.name), file.bytes) for file in bundle.files)
    return sum(wanted if found > wanted else wanted - found for found, wanted in sizes)


def _read(path: Path, upto: int, say: Say, verb: str) -> tuple["hashlib._Hash", int, float]:
    """先頭から `upto` バイトまでを読んで、ハッシュ値を計算する。読めた量と、かかった時間も返す。"""
    digest, meter, position = hashlib.sha256(), _Meter(say, verb, upto), 0
    try:
        with path.open("rb") as file:
            while position < upto and (chunk := file.read(min(_CHUNK, upto - position))):
                digest.update(chunk)
                position += len(chunk)
                meter.moved_to(position, len(chunk))
    except OSError as error:
        raise problems.cannot_read(path, error) from None
    return digest, position, meter.seconds


def difference(path: Path, file: LockedFile, say: Say) -> tuple[str, Taken]:
    """永続領域から全部を読み、固定表と違うところを返す。同じなら空。"""
    if (size := size_of(path)) != file.bytes:
        return f"大きさが {size:,} バイトで、正しくは {file.bytes:,} バイト", Taken()
    digest, count, seconds = _read(path, file.bytes, say, "読み直し")
    taken = Taken(read_bytes=count, read_seconds=seconds)
    if count != file.bytes:
        return f"{count:,} バイトまでしか読めません。正しくは {file.bytes:,} バイト", taken
    if digest.hexdigest() != file.sha256:
        return "大きさは同じで、中身のハッシュ値が違います", taken
    return "", taken


def fetch(bundle: Bundle, models: Path, source: Source, say: Say) -> Taken:
    """置いてあるものを読んで確かめ、足りないか違うファイルだけを受け取り、最後に記録を置く。"""
    folder = bundle.folder(models)
    total = Taken()
    try:
        # 1段ずつ作る。永続領域が外れたあとの、同じ名前の空の場所に、途中から作り始めないため
        for place in (models, folder.parent, folder):
            place.mkdir(exist_ok=True)
        # 確かめ終えた記録があるのに短いものは、途中まで受け取ったものではなく、後から壊れたもの
        partial = not (folder / RECORD).exists()
        for file in bundle.files:
            total += _prepare(folder / file.name, bundle, file, source, say, partial=partial)
        if inspect(bundle, models):
            record = {
                **bundle.record(),
                "verified_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "received_seconds": round(total.received_seconds, 1),
                "read_seconds": round(total.read_seconds, 1),
            }
            store.write_file(folder / RECORD, (json.dumps(record, ensure_ascii=False, indent=1) + "\n").encode())
    except OSError as error:
        problem = problems.volume_full if is_disk_full(error) else problems.not_written
        raise problem(folder, error) from None
    return total


def _prepare(path: Path, bundle: Bundle, file: LockedFile, source: Source, say: Say, *, partial: bool) -> Taken:
    """1つのファイルを、固定表と同じ中身にする。`partial` なら、短いものの続きを受け取る。"""
    taken = Taken()
    found = size_of(path)
    if found == file.bytes:
        # 前回、最後まで受け取れている。中身も同じなら、受け取り直さない
        different, taken = difference(path, file, say)
        if not different:
            say(f"  {file.name}　置いてあったものが、固定表と一致しました。")
            return taken
        say(f"  {file.name}　置いてあったものは、固定表と違います。最初から受け取り直します。")
        found = 0
    elif found > file.bytes or not partial:
        found = 0
    # 先に記録を外す。この後どこで止まっても、書きかけのものが、完成したものと扱われることはない
    path.with_name(RECORD).unlink(missing_ok=True)
    taken += _receive(path, bundle, file, source, say, found)
    _drop_cache(path)
    different, read = difference(path, file, say)
    if different:
        raise problems.read_differs(file.name, different)
    say(f"  {file.name}　永続領域から読み直して、固定表と一致しました（{speed(read.read_bytes, read.read_seconds)}）。")
    return taken + read


def _receive(path: Path, bundle: Bundle, file: LockedFile, source: Source, say: Say, found: int) -> Taken:
    if found:
        try:
            return _receive_from(path, bundle, file, source, say, found)
        except OSError as error:
            if is_disk_full(error):
                raise
            # 途中からの書き足しを受け付けない保存先でも、最初からなら書ける
            say(f"  {file.name}　途中から書き足せないため、最初から受け取り直します（{type(error).__name__}）。")
    return _receive_from(path, bundle, file, source, say, 0)


def _receive_from(path: Path, bundle: Bundle, file: LockedFile, source: Source, say: Say, position: int) -> Taken:
    """`position` バイト目から受け取って、書く。切れたら、受け取ったところから、つなぎ直す。"""
    writer = path.open("ab" if position else "wb")
    try:
        digest = hashlib.sha256()
        if position:
            say(f"  {file.name}　{position / 1e9:,.2f} GB まで置いてあります。確かめてから、続きを受け取ります。")
            digest, position, _ = _read(path, position, say, "確かめ中")
        say(f"  {file.name}　受け取っています（{problems.amount(file.bytes - position)}）。")
        meter, best, tries = _Meter(say, "受け取り", file.bytes), position, 0
        while position < file.bytes:
            try:
                with source.open(bundle, file, position) as body:
                    if body.start != position:
                        # 続きから送れない配布元だった
                        writer.close()
                        writer = path.open("wb")
                        digest, position = hashlib.sha256(), 0
                    while position < file.bytes:
                        if not (chunk := body.read(min(_CHUNK, file.bytes - position))):
                            raise Interrupted("最後まで送られないうちに、接続が閉じられました")
                        writer.write(chunk)
                        digest.update(chunk)
                        position += len(chunk)
                        meter.moved_to(position, len(chunk))
            except Interrupted as error:
                best, tries = (position, 0) if position > best else (best, tries)
                if tries == len(_WAITS):
                    raise problems.not_received(file.name, str(error)) from None
                say(f"    接続が切れました（{error}）。{_WAITS[tries]}秒後に、つなぎ直します。")
                time.sleep(_WAITS[tries])
                tries += 1
        writer.flush()
        _sync(writer.fileno())
    finally:
        writer.close()
    if digest.hexdigest() != file.sha256:
        raise problems.received_differs(file.name, "大きさは同じで、中身のハッシュ値が違います")
    say(f"  {file.name}　受け取りました（{speed(meter.moved, meter.seconds)}）。")
    return Taken(received_bytes=meter.moved, received_seconds=meter.seconds)


def _sync(number: int) -> None:
    """保存先まで届かせる。受け付けない保存先では、閉じたときに届く。"""
    try:
        os.fsync(number)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise


def _drop_cache(path: Path) -> None:
    """書いたばかりの内容を、このPodのメモリーからではなく、保存先から読み直せるようにする。"""
    if advise := getattr(os, "posix_fadvise", None):
        try:
            with path.open("rb") as file:
                advise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
