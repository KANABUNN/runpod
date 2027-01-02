"""実モデルで使う構成の、ただ1つの固定表（gemma.json）。

取得して確かめる側（model_setup）と、起動する側（runpod_manager）が、同じ表を読む。
表と違うものは、取得も起動もしない。`main` の最新版や別の量子化版へ、自動で切り替えない。

永続領域では、版ごとのフォルダーに置き、確かめ終えた記録（verified.json）を最後に作る。
記録がないもの、記録やファイルの大きさが表と違うものは、使わない。

    <永続領域>/models/
      gemma-4-31B-it-GGUF/<リビジョン>/   モデル本体と画像入力部、verified.json
      llama.cpp/<コミット>/               推論サーバーの配布物、verified.json
"""

import json
import os
import pkgutil
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RECORD = "verified.json"
RECORD_FORMAT = 1

_NAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,127}")
_REPO = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]*/[0-9A-Za-z][0-9A-Za-z._-]*")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# 記録は小さい。これより大きければ、壊れているとみなす
_MAX_RECORD_BYTES = 64 * 1024


@dataclass(frozen=True)
class LockedFile:
    name: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class Bundle:
    """同じ版として扱うファイルの組。"""

    repo_id: str
    revision: str
    files: tuple[LockedFile, ...]

    @property
    def bytes(self) -> int:
        return sum(file.bytes for file in self.files)

    def folder(self, models: Path) -> Path:
        """置き場所。版が違えばフォルダーも違うので、前の版を上書きしない。"""
        return models / self.repo_id.partition("/")[2] / self.revision

    def record(self) -> dict[str, Any]:
        """確かめ終えた記録に書く内容。日時などは、書く側が足す。"""
        return {
            "format": RECORD_FORMAT,
            "repo_id": self.repo_id,
            "revision": self.revision,
            "files": [{"name": f.name, "bytes": f.bytes, "sha256": f.sha256} for f in self.files],
        }


@dataclass(frozen=True)
class Lock:
    model: Bundle
    server: Bundle
    server_version: str
    server_build: str
    # 配布物が作られた環境（Ubuntu 24.04）の、基本ライブラリの版。これより古い環境では、動かないことがある
    server_glibc: tuple[int, ...]

    @property
    def body(self) -> LockedFile:
        """モデル本体。"""
        return self.model.files[0]

    @property
    def projector(self) -> LockedFile:
        """画像入力部。"""
        return self.model.files[1]

    def is_this_server(self, build_info: str) -> bool:
        """推論サーバーが名乗る版（b13368-7b923e60 の形）が、表のコミットと同じか。"""
        short = build_info.rpartition("-")[2]
        return len(short) >= 7 and self.server.revision.startswith(short)


# --- 表を読む ----------------------------------------------------------


def _bundle(row: dict[str, Any]) -> Bundle:
    files = tuple(LockedFile(f["name"], f["bytes"], f["sha256"]) for f in row["files"])
    if not _REPO.fullmatch(row["repo_id"]) or not _NAME.fullmatch(row["revision"]):
        raise ValueError("配布元かリビジョンの形が違います")
    for file in files:
        if not _NAME.fullmatch(file.name) or not _SHA256.fullmatch(file.sha256):
            raise ValueError(f"{file.name} の名前かハッシュ値の形が違います")
        if type(file.bytes) is not int or file.bytes <= 0:
            raise ValueError(f"{file.name} の大きさが正しくありません")
    return Bundle(row["repo_id"], row["revision"], files)


def parse(data: bytes) -> Lock:
    table = json.loads(data)
    model, server = _bundle(table["model"]), _bundle(table["server"])
    if len(model.files) != 2 or not server.files:
        raise ValueError("ファイルの数が違います")
    about = table["server"]
    glibc = tuple(int(number) for number in about["glibc"].split("."))
    return Lock(model, server, about["version"], about["build"], glibc)


def load() -> Lock:
    """同梱した表。圧縮した配布物（restore.pyz）の中からも読める。"""
    data = pkgutil.get_data(__name__, "gemma.json")
    assert data is not None
    return parse(data)


# --- 置いてあるものを、読むだけで確かめる --------------------------------


@dataclass(frozen=True)
class Gap:
    """使えない理由。

    absent       置き場所がない（まだ取得していない）
    unfinished   確かめ終えた記録がない（取得や確認の最中か、途中で止まった）
    different    記録の内容が、表と違う
    missing      記録はあるのに、ファイルがない
    size         ファイルの大きさが、表と違う
    unreadable   読み取れない
    """

    kind: str
    name: str = ""
    found: int | None = None
    wanted: int | None = None


def inspect(bundle: Bundle, models: Path) -> Gap | None:
    """記録と、ファイルの有無と大きさだけを確かめる。中身は読まないので、すぐに終わる。"""
    folder = bundle.folder(models)
    try:
        if not folder.is_dir():
            return Gap("absent")
        try:
            with (folder / RECORD).open("rb") as file:
                data = file.read(_MAX_RECORD_BYTES + 1)
        except FileNotFoundError:
            return Gap("unfinished")
        if not _same_record(data, bundle):
            return Gap("different", RECORD)
        for file in bundle.files:
            try:
                size = os.stat(folder / file.name).st_size
            except FileNotFoundError:
                return Gap("missing", file.name)
            if size != file.bytes:
                return Gap("size", file.name, size, file.bytes)
    except OSError as error:
        return Gap("unreadable", type(error).__name__)
    return None


def _same_record(data: bytes, bundle: Bundle) -> bool:
    try:
        found = json.loads(data)
        return {key: found[key] for key in bundle.record()} == bundle.record()
    except (ValueError, LookupError, TypeError, RecursionError):
        return False
