"""配布元。この準備の処理で、外部と通信するのは、このファイルだけ。

尋ねる相手も、受け取るものも、固定表（model_lock）から組み立てる。取得を始める前に、名前、バイト数、
SHA-256 を配布元の情報と照合し、1つでも違えば止まる。最新版や別の量子化版を探すことはない。

鍵やトークンは使わない。読み取りだけを頼み、利用者やPodについての情報は送らない。
"""

import http.client
import json
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

from model_lock import Bundle, Lock, LockedFile
from restore.problems import original

from . import problems

MODELS_HOST = "huggingface.co"
SERVER_HOST = "github.com"
# 接続してよい相手。実際のファイルは、ここから別の置き場所へ転送される
HOSTS = {
    MODELS_HOST,
    SERVER_HOST,
    "api.github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
_SUFFIXES = (".huggingface.co", ".hf.co")
_TIMEOUT = 60
# 配布元の情報は小さい。これより大きければ、想定した相手ではない
_MAX_ANSWER = 16 * 1024 * 1024
# 時間をおけば直ることのある応答
_PASSING = {408, 429, 500, 502, 503, 504}


class Interrupted(Exception):
    """受け取りが途中で切れた。つなぎ直せば、続きから進めることがある。"""


class Response(Protocol):
    status: int
    headers: Any

    def read(self, size: int = ..., /) -> bytes: ...
    def close(self) -> None: ...


Opener = Callable[[str, dict[str, str]], Response]


def allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    plain = parts.scheme == "https" and parts.port is None and parts.username is None
    return plain and (host in HOSTS or host.endswith(_SUFFIXES))


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        if not allowed(newurl):
            raise urllib.error.URLError(f"決めた配布元ではない {urlsplit(newurl).hostname} へ転送されました")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url: str, headers: dict[str, str]) -> Response:
    if not allowed(url):
        raise urllib.error.URLError(f"決めた配布元ではありません（{urlsplit(url).hostname}）")
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.build_opener(SafeRedirect).open(request, timeout=_TIMEOUT)


class Body:
    """受け取っている途中のファイル。`start` は、実際に送られてくる最初の位置。"""

    def __init__(self, response: Response, start: int) -> None:
        self._response = response
        self.start = start

    def read(self, size: int) -> bytes:
        try:
            return self._response.read(size)
        except (OSError, http.client.HTTPException) as error:
            raise Interrupted(original(error)) from None

    def __enter__(self) -> "Body":
        return self

    def __exit__(self, *_: object) -> None:
        self._response.close()


class Source:
    def __init__(self, lock: Lock, opener: Opener = open_url) -> None:
        self._lock = lock
        self._open = opener

    def _is_model(self, bundle: Bundle) -> bool:
        return bundle is self._lock.model

    def host(self, bundle: Bundle) -> str:
        return MODELS_HOST if self._is_model(bundle) else SERVER_HOST

    def url(self, bundle: Bundle, file: LockedFile) -> str:
        """決めた版の、決めたファイル。`main` のような、後で中身の変わる名前は使わない。"""
        if self._is_model(bundle):
            return f"https://{MODELS_HOST}/{bundle.repo_id}/resolve/{bundle.revision}/{quote(file.name)}"
        build = self._lock.server_build
        return f"https://{SERVER_HOST}/{bundle.repo_id}/releases/download/{build}/{quote(file.name)}"

    # --- 取得を始める前の照合 -----------------------------------------------

    def confirm(self, bundle: Bundle) -> None:
        """配布元にある名前、バイト数、SHA-256 が、固定表と同じか。違えば、説明を伝えて止まる。"""
        host = self.host(bundle)
        try:
            found = self._listed(bundle)
        except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as error:
            raise problems.unreadable_answer(host, original(error)) from None
        different = []
        for file in bundle.files:
            size, sha256 = found.get(file.name, (None, None))
            if size is None:
                different.append(f"{file.name}：決めた版にありません")
            elif (size, sha256) != (file.bytes, file.sha256):
                different.append(
                    f"{file.name}：固定表は {file.bytes:,} バイト、{file.sha256}。配布元は {size} バイト、{sha256}"
                )
        if different:
            raise problems.source_differs(host, different)

    def _listed(self, bundle: Bundle) -> dict[str, tuple[int, str]]:
        """配布元にあるファイルの、バイト数と SHA-256。"""
        if self._is_model(bundle):
            rows = self._ask(f"https://{MODELS_HOST}/api/models/{bundle.repo_id}/tree/{bundle.revision}")
            return {row["path"]: (row["size"], row["lfs"]["oid"]) for row in rows if row.get("lfs")}
        build = self._lock.server_build
        release = self._ask(f"https://api.github.com/repos/{bundle.repo_id}/releases/tags/{build}")
        if release["target_commitish"] != bundle.revision:
            detail = f"{build} のコミット：固定表は {bundle.revision}、配布元は {release['target_commitish']}"
            raise problems.source_differs(SERVER_HOST, [detail])
        return {
            asset["name"]: (asset["size"], str(asset.get("digest")).removeprefix("sha256:"))
            for asset in release["assets"]
        }

    def _ask(self, url: str) -> Any:
        host = urlsplit(url).hostname or ""
        try:
            response = self._open(url, {"Accept": "application/json"})
            try:
                data = response.read(_MAX_ANSWER + 1)
            finally:
                response.close()
        except urllib.error.HTTPError as error:
            error.close()
            raise problems.refused(host, error.code) from None
        except (OSError, http.client.HTTPException) as error:
            raise _unreachable(host, error) from None
        if len(data) > _MAX_ANSWER:
            raise ValueError("応答が大きすぎます")
        return json.loads(data)

    # --- 取得 ---------------------------------------------------------

    def open(self, bundle: Bundle, file: LockedFile, start: int) -> Body:
        """`start` バイト目から受け取る。配布元が続きから送れなければ、先頭からになる。"""
        host = self.host(bundle)
        headers = {"Range": f"bytes={start}-"} if start else {}
        try:
            response = self._open(self.url(bundle, file), headers)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code in _PASSING:
                raise Interrupted(f"配布元の応答 {error.code}") from None
            raise problems.refused(host, error.code) from None
        except (OSError, http.client.HTTPException) as error:
            if _untrusted(error):
                raise _unreachable(host, error) from None
            raise Interrupted(original(error)) from None
        position = start if response.status == 206 else 0
        if (total := _total(response, position)) not in (None, file.bytes):
            response.close()
            detail = f"大きさ：固定表は {file.bytes:,} バイト、配布元は {total:,} バイト"
            raise problems.offer_differs(host, file.name, "頼んだ位置からの続きではありません" if total < 0 else detail)
        return Body(response, position)


def _total(response: Response, position: int) -> int | None:
    """応答の見出しから分かる、ファイル全体の大きさ。分からなければ None。"""
    try:
        if response.status == 206:
            span, _, total = response.headers["Content-Range"].removeprefix("bytes ").partition("/")
            if int(span.partition("-")[0]) != position:
                return -1  # 頼んだ位置ではない
            return None if total == "*" else int(total)
        return int(response.headers["Content-Length"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _untrusted(error: Exception) -> bool:
    return isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError)


def _unreachable(host: str, error: Exception) -> Exception:
    problem = problems.certificate if _untrusted(error) else problems.cannot_reach
    return problem(host, original(error))
