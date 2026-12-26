"""決めた取得元からファイルを取り、固定表と照合する。

取得済みのものは、大きさとハッシュ値が合っていれば取り直さない。合わないものは使わず、消して取り直す。
"""

import hashlib
import http.client
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from restore.problems import Problem, original
from restore.store import sha256

from .sources import Item

STAGE = "配布物の取得"
# 接続してよい相手。GitHubの配布物は、下の2つへ転送される
HOSTS = {
    "files.pythonhosted.org",
    "github.com",
    "raw.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
_PARALLEL = 6
_CHUNK = 256 * 1024


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in HOSTS and parts.port is None and parts.username is None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        if not _allowed(newurl):
            raise urllib.error.URLError(f"決めた取得元ではない {urlsplit(newurl).hostname} へ転送されました")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):  # noqa: ANN202
    if not _allowed(url):
        raise urllib.error.URLError(f"決めた取得元ではありません（{url}）")
    return urllib.request.build_opener(_SafeRedirect).open(url, timeout=60)


def is_right(path: Path, item: Item) -> bool:
    try:
        return path.stat().st_size == item.size and sha256(path) == item.sha256
    except OSError:
        return False


def _failed(item: Item, detail: str, raw: str = "") -> Problem:
    return Problem(
        "FETCH_FAILED",
        STAGE,
        f"{item.file} を取得できません（{detail}）。",
        (
            "インターネットの接続を確かめて、もう一度実行してください。取得できたものは、取り直しません。",
            f"手動で用意する場合は、次のアドレスのファイルを、取得したファイルの置き場所に入れてください。{item.url}",
        ),
        raw=raw,
    )


def _get(item: Item, folder: Path, open_url: Callable[[str], object]) -> None:
    draft = folder / f"{item.file}.part"
    digest, size = hashlib.sha256(), 0
    try:
        with open_url(item.url) as response, draft.open("wb") as writer:
            # 決めた大きさより大きければ、最後まで受け取らずにやめる
            while size <= item.size and (chunk := response.read(_CHUNK)):
                digest.update(chunk)
                size += len(chunk)
                writer.write(chunk)
        if (size, digest.hexdigest()) != (item.size, item.sha256):
            raise _failed(item, "取得したものが、固定表の大きさやハッシュ値と一致しません")
        draft.replace(folder / item.file)
    except (OSError, http.client.HTTPException) as error:
        raise _failed(item, "通信か書き込みの失敗", original(error)) from None
    finally:
        draft.unlink(missing_ok=True)


def fetch(
    items: Iterable[Item], folder: Path, *, offline: bool = False, open_url: Callable[[str], object] = _open
) -> tuple[int, int]:
    """足りないものだけを取得する。取得した件数と大きさを返す。"""
    folder.mkdir(parents=True, exist_ok=True)
    items = list(items)
    with ThreadPoolExecutor(_PARALLEL) as pool:
        right = pool.map(lambda item: is_right(folder / item.file, item), items)
        missing = [item for item, ok in zip(items, right, strict=True) if not ok]
        if missing and offline:
            names = "".join(f"\n{item.file}  {item.url}" for item in missing)
            raise Problem(
                "NOT_FETCHED",
                STAGE,
                f"接続しない指定（--offline）ですが、{len(missing)}件のファイルが {folder} にないか、壊れています。",
                (
                    "接続できるPCで原文のアドレスから取得し、同じ名前でこのフォルダーに入れてください。",
                    "接続してよければ、--offline を付けずに実行してください。",
                ),
                raw=names.strip(),
            )
        jobs = [pool.submit(_get, item, folder, open_url) for item in missing]
        try:
            for job in jobs:
                job.result()
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    return len(missing), sum(item.size for item in missing)
