"""モデルの準備。配布元の代わりを、このPCの中（127.0.0.1）だけで動かして確かめる。

本物と同じ手順（情報の照合、取得、読み直し、記録）を、数百KBの代わりのファイルで行う。
本物の配布元には接続せず、本物のモデルも使わない。
"""

import ast
import contextlib
import errno
import hashlib
import inspect
import io
import json
import os
import re
import shlex
import shutil
import ssl
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import model_setup
from model_lock import RECORD, load, parse
from model_lock import inspect as look
from model_setup import cli, place, problems, source
from restore.area import try_lock
from restore.machine import Machine
from restore.problems import Problem
from tests.restoring import Restoring, snapshot

SETUP = Path(model_setup.__file__).parent
JAPANESE = re.compile(r"[ぁ-んァ-ン一-龥]")
# 表示に出る、そのまま実行できるコマンド。日本語の文の途中にあっても、続きの文は含めない
SHOWN = re.compile(r'(?:sh (?:"[^"]*"|[!-~]+)|restore\.pyz) model(?: (?:"[^"]*"|[!-~]+))+')
# 取得する対象の3通り
TARGETS = ("server", "model", None)
# 照合が合わないときの、最初の指定と、違っているもの。指定がなければ、どちらが違うこともある
MISMATCHES = (("server", "server"), ("model", "model"), (None, "server"), (None, "model"))
LABELS = {"server": "推論サーバー", "model": "会話AIのモデル"}
# 「影響」に示す、対象ごとの状態
USABLE = "使える状態のままです"
DIFFERS = "中身が固定表と一致していません。一致を確かめるまで、起動には使わないでください"
UNREAD = "まだ読み直し終えていないため、固定表と一致するか分かりません"
NOT_READY = "まだ使えません。確かめ終えるまで、起動には使われません"
COMMIT = "7b923e60" + "a" * 32
REVISION = "f39d3801" + "b" * 32
FILES = {
    "model": {"tiny-Q8_0.gguf": os.urandom(700_000), "mmproj-tiny.gguf": os.urandom(90_000)},
    "server": {"llama-b1.tar.gz": os.urandom(150_000), "cudart-llama-b1.tar.gz": os.urandom(60_000)},
}


def _rows(files: dict[str, bytes]) -> list[dict[str, Any]]:
    return [{"name": n, "bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()} for n, d in files.items()]


LOCK = parse(
    json.dumps({
        "model": {"repo_id": "maker/tiny-GGUF", "revision": REVISION, "files": _rows(FILES["model"])},
        "server": {
            "repo_id": "maker/llama.cpp", "revision": COMMIT, "version": "v1", "build": "b1", "glibc": "2.39",
            "files": _rows(FILES["server"]),
        },
    }).encode()
)  # fmt: skip


def shown_commands(text: str) -> list[list[str]]:
    """表示に出ているコマンドを、シェルと同じ決まりで引数に分ける。返すのは `model` より後ろ。"""
    found = [shlex.split(line) for line in SHOWN.findall(text)]
    return [words[words.index("model") + 1 :] for words in found]


def without_places(words: list[str]) -> list[str]:
    """場所の指定（値を1つずつ取る3つ）を除いた、操作と項目。"""
    places = {words.index(name) for name in ("--persistent", "--temporary", "--volume-id")}
    return [word for number, word in enumerate(words) if not {number, number - 1} & places]


class Distributor:
    """配布元の代わり。届いた要求を控え、切断や差し替えを再現する。"""

    def __init__(self) -> None:
        self.files = {name: data for group in FILES.values() for name, data in group.items()}
        # 配布元が答える情報。変えると、差し替えられたことになる
        self.listed = {row["name"]: dict(row) for group in FILES.values() for row in _rows(group)}
        self.commit = COMMIT
        self.requests: list[tuple[str, str | None]] = []
        # 1回の接続で送る量の上限。続きからの要求に応じるか。応答の番号
        self.cut: list[int] = []
        self.ranges = True
        # 続きを頼まれたときに、答える位置をずらす量
        self.shift = 0
        self.status: dict[str, int] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                outer.answer(self)

            def log_message(self, *_: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def open(self, url: str, headers: dict[str, str]) -> Any:
        """本物の取得先を、このPCの中の同じ場所に読み替える。許した相手かは、本物の決まりで確かめる。"""
        assert source.allowed(url), url
        local = f"http://127.0.0.1:{self._server.server_port}{url.removeprefix('https:/')}"
        return urllib.request.urlopen(urllib.request.Request(local, headers=headers), timeout=5)

    def asked(self, name: str) -> list[str | None]:
        """そのファイルを求めた要求の、始まりの位置。"""
        return [span for path, span in self.requests if path.endswith("/" + name)]

    def answer(self, request: BaseHTTPRequestHandler) -> None:
        path, name = request.path, request.path.rpartition("/")[2]
        span = request.headers.get("Range")
        self.requests.append((path, span))
        status = next((code for part, code in self.status.items() if part in path), 200)
        if status != 200:
            request.send_error(status)
            return
        if path == f"/huggingface.co/api/models/maker/tiny-GGUF/tree/{REVISION}":
            rows = [self.listed[name] for name in FILES["model"] if name in self.listed]
            found: Any = [{"type": "file", "path": "README.md", "size": 5}]
            found += [{"path": r["name"], "size": r["bytes"], "lfs": {"oid": r["sha256"], "size": r["bytes"]}} for r in rows]
            self.send(request, json.dumps(found).encode())
        elif path == "/api.github.com/repos/maker/llama.cpp/releases/tags/b1":
            rows = [self.listed[name] for name in FILES["server"] if name in self.listed]
            assets = [{"name": r["name"], "size": r["bytes"], "digest": f"sha256:{r['sha256']}"} for r in rows]
            self.send(request, json.dumps({"target_commitish": self.commit, "assets": assets}).encode())
        elif path in {f"/huggingface.co/maker/tiny-GGUF/resolve/{REVISION}/{n}" for n in FILES["model"]} | {
            f"/github.com/maker/llama.cpp/releases/download/b1/{n}" for n in FILES["server"]
        }:
            start = int(span.removeprefix("bytes=").rstrip("-")) if span and self.ranges else 0
            self.send(request, self.files[name], start, partial=bool(span) and self.ranges)
        else:
            request.send_error(404)

    def send(self, request: BaseHTTPRequestHandler, data: bytes, start: int = 0, partial: bool = False) -> None:
        body = data[start:]
        request.send_response(206 if partial else 200)
        request.send_header("Content-Length", str(len(body)))
        if partial:
            request.send_header("Content-Range", f"bytes {start + self.shift}-{len(data) - 1}/{len(data)}")
        request.end_headers()
        if self.cut and len(body) > 1000:
            request.wfile.write(body[: self.cut.pop(0)])
            request.close_connection = True
        else:
            request.wfile.write(body)


class Preparing(Restoring):
    def setUp(self) -> None:
        super().setUp()
        self.distributor = Distributor()
        self.addCleanup(self.distributor.close)
        waits = mock.patch.object(place, "_WAITS", (0, 0, 0))
        waits.start()
        self.addCleanup(waits.stop)
        self.model = LOCK.model.folder(self.kit.models)
        self.server = LOCK.server.folder(self.kit.models)
        # 準備の前からあるもの。最後まで変わらないことを確かめる
        self.before = snapshot(self.persistent)

    def run_model(self, *arguments: str, opener: source.Opener | None = None, **changed: str) -> tuple[int, str]:
        places = {"persistent": str(self.persistent), "temporary": str(self.temporary), "volume-id": self.volume_id}
        places |= {name.replace("_", "-"): value for name, value in changed.items()}
        given = [part for name, value in places.items() for part in (f"--{name}", value)]
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            code = cli.main([*arguments, *given, "--rehearsal"], LOCK, opener or self.distributor.open)
        return code, shown.getvalue()

    def fetched(self, *arguments: str) -> str:
        code, text = self.run_model("fetch", *arguments)
        self.assertEqual(code, 0, text)
        return text

    def refused(self, *arguments: str, expected: tuple[str, ...], **options: Any) -> str:
        code, text = self.run_model(*arguments, **options)
        self.assertEqual(code, 1, text)
        self.assert_explained(text, *expected)
        return text

    def damage(self, part: str) -> Path:
        """1バイトだけを変える。大きさは同じなので、記録と大きさだけの点検では分からない。"""
        bundle, name = getattr(LOCK, part), next(iter(FILES[part]))
        path = bundle.folder(self.kit.models) / name
        data = bytearray(path.read_bytes())
        data[1000] ^= 1
        path.write_bytes(data)
        self.assertIsNone(look(bundle, self.kit.models))
        return path

    def states(self, text: str) -> dict[str, str]:
        """「影響」に出た、対象ごとの状態。"""
        return dict(re.findall(r"(?m)^ +(?:影響 +)?(推論サーバー|会話AIのモデル)は、(.+)。$", text))

    def assert_ready(self) -> None:
        for bundle, files in ((LOCK.model, FILES["model"]), (LOCK.server, FILES["server"])):
            self.assertIsNone(look(bundle, self.kit.models))
            folder = bundle.folder(self.kit.models)
            self.assertEqual({p.name for p in folder.iterdir()}, {*files, RECORD})
            for name, data in files.items():
                self.assertEqual((folder / name).read_bytes(), data, name)
        after = snapshot(self.persistent)
        self.assertEqual({name: after.get(name) for name in self.before}, self.before, "前からあったものが変わっています")

    # --- 点検 ---------------------------------------------------------

    def test_check_writes_and_fetches_nothing(self) -> None:
        """第4回T03：何も付けなければ点検だけ。配布元へは情報だけを尋ね、ファイルの取得も書き込みもしない"""
        code, text = self.run_model()
        self.assertEqual(code, 0, text)
        for row in _rows(FILES["model"]) + _rows(FILES["server"]):
            self.assertIn(f"{row['name']}　{row['bytes']:,} バイト", text)
            self.assertIn(row["sha256"], text)
        self.assertIn("まだ取得していない", text)
        self.assertRegex(text, r"合格 +配布元との照合 +会話AIのモデル")
        self.assertIn("準備は、まだ終わっていません", text)
        self.assertEqual({p.split("/")[1] for p, _ in self.distributor.requests}, {"huggingface.co", "api.github.com"})
        self.assertEqual(len(self.distributor.requests), 2)
        self.assert_untouched(self.before)
        self.assertFalse(self.temporary.exists())
        self.distributor.requests.clear()
        self.assertIn("--offline のため、確かめていない", self.run_model("check", "--offline")[1])
        self.assertEqual(self.distributor.requests, [])

    def test_old_system_is_noticed_before_fetching(self) -> None:
        """第4回T03：推論サーバーの配布物より古いPodでは、モデルを取得する前に、先に確かめることを知らせる"""
        self.assertEqual(load().server_glibc, (2, 39))
        for found, expected in (
            ((2, 35), r"注意 +基本ライブラリ +glibc 2\.35。.*2\.39 .*--only server で先に取得"),
            ((2, 9), r"注意 +基本ライブラリ +glibc 2\.9。"),
            ((2, 39), r"合格 +基本ライブラリ +glibc 2\.39。"),
            ((2, 41), r"合格 +基本ライブラリ +glibc 2\.41。"),
        ):
            with self.subTest(found), mock.patch.object(Machine, "glibc", found):
                for command in ("check", "fetch"):
                    code, text = self.run_model(command, "--only", "server")
                    self.assertEqual(code, 0, text)
                    self.assertRegex(text, expected)
                # モデルだけなら、関係しない
                self.assertNotIn("基本ライブラリ", self.run_model("check", "--offline", "--only", "model")[1])
        with mock.patch.object(Machine, "glibc", None):
            self.assertNotIn("基本ライブラリ", self.run_model()[1])

    def test_wrong_place_is_refused_first(self) -> None:
        """第4回T03：識別番号の違う保存先には、配布元へ尋ねる前に、何も書き込まずに止まる"""
        for command in ("check", "fetch", "verify"):
            text = self.refused(command, volume_id="別の番号".encode().hex(), expected=("識別番号",))
            self.assertIn("永続領域には、何も書き込んでいません", text)
        self.assertEqual(self.distributor.requests, [])
        self.assert_untouched(self.before)

    def test_source_that_changed_is_refused(self) -> None:
        """第4回T03：配布元の名前、バイト数、SHA-256、コミットの1つでも固定表と違えば、取得を始めない"""
        name = "tiny-Q8_0.gguf"
        original = dict(self.distributor.listed[name])
        changes = (
            ("大きさ", lambda d: d.listed[name].update(bytes=original["bytes"] + 1)),
            ("ハッシュ値", lambda d: d.listed[name].update(sha256="0" * 64)),
            ("ない", lambda d: d.listed.pop(name)),
            ("コミット", lambda d: setattr(d, "commit", "0" * 40)),
        )
        for label, change in changes:
            with self.subTest(label):
                change(self.distributor)
                text = self.refused("fetch", expected=("固定表と一致しません", "何も取得していません", "自動で切り替えません"))
                self.assertIn("取得を止めて", text)
                self.assertEqual(shown_commands(text), [], "配布元が違うのに、やり直しを勧めています")
                self.assertEqual([p for p, _ in self.distributor.requests if "/resolve/" in p or "/download/" in p], [])
                self.assert_untouched(self.before)
                self.distributor.listed[name], self.distributor.commit = dict(original), COMMIT

    def test_answers_that_cannot_be_used(self) -> None:
        """第4回T03：登録が必要、ない、多すぎる、読めない、つながらない、証明書の問題を、区別して説明する"""
        for status, expected in ((401, "鍵やトークンを使いません"), (404, "なくなった"), (429, "回数が多すぎます")):
            self.distributor.status = {"huggingface.co/api": status}
            self.refused("check", expected=(f"応答を断りました（{status}）", expected, "自動で切り替えません"))
        self.distributor.status = {}

        def answer(data: bytes) -> source.Opener:
            return lambda url, headers: mock.Mock(read=io.BytesIO(data).read, close=lambda: None, status=200)

        for data in (b"<html>", b"[]x", b"{}", b'{"target_commitish": 1}', b"[" * 100_000):
            self.refused("check", opener=answer(data), expected=("応答を読み取れません",) if data != b'{"target_commitish": 1}' else ("一致しません",))

        def fails(error: OSError) -> source.Opener:
            def run(url: str, headers: dict[str, str]) -> Any:
                raise error

            return run

        untrusted = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed"))
        self.refused("check", opener=fails(urllib.error.URLError("timed out")), expected=("接続できません", "--offline"))
        self.refused("check", opener=fails(untrusted), expected=("証明書", "ca-certificates"))
        self.assert_untouched(self.before)

    def test_space_is_measured_first(self) -> None:
        """第4回T03：空きが足りなければ、取得を始めずに止まる。確かめ方を示し、指定すれば続けられる"""
        with mock.patch.object(Machine, "free_bytes", lambda self, path: 900_000):
            self.refused("fetch", expected=("空きが足りません", "--skip-space-check"))
            self.assertEqual([p for p, _ in self.distributor.requests if "/resolve/" in p or "/download/" in p], [])
            self.assert_untouched(self.before)
            # 途中まであれば、残りの分だけを数える
            self.model.mkdir(parents=True)
            (self.model / "tiny-Q8_0.gguf").write_bytes(FILES["model"]["tiny-Q8_0.gguf"][:300_000])
            self.fetched()
        self.assert_ready()

    # --- 取得 ---------------------------------------------------------

    def test_fetch_then_reuse(self) -> None:
        """第4回T11：取得し、読み直して確かめ、最後に記録を置く。次からは、取得も尋ねることもしない"""
        written: list[str] = []
        real = Path.open

        def watch(path: Path, mode: str = "r", *args: Any, **options: Any) -> Any:
            if set(mode) & set("wax+") and path.is_relative_to(self.persistent):
                written.append(path.name)
            return real(path, mode, *args, **options)

        with mock.patch.object(Path, "open", watch):
            text = self.fetched()
        self.assertEqual(written, [*FILES["server"], RECORD, *FILES["model"], RECORD])
        self.assert_ready()
        for part in ("受け取りました", "永続領域から読み直して、固定表と一致しました", "取得 ", "読み直し ", "取得し直す必要はありません"):
            self.assertIn(part, text)
        record = json.loads((self.model / RECORD).read_bytes())
        self.assertLessEqual({"verified_at", "received_seconds", "read_seconds"}, set(record))
        after = snapshot(self.persistent)
        self.distributor.requests.clear()
        for command in ("fetch", "check"):
            self.assertIn("取得するものはありません", self.run_model(command)[1])
        code, text = self.run_model("verify")
        self.assertEqual(code, 0, text)
        self.assertIn("すべて、固定表と一致しました", text)
        self.assertEqual(self.distributor.requests, [])
        self.assertEqual(snapshot(self.persistent), after)

    def test_only_one_kind(self) -> None:
        """第4回T11：推論サーバーだけを先に取得して、実機で動くかを確かめられる"""
        self.fetched("--only", "server")
        self.assertIsNone(look(LOCK.server, self.kit.models))
        self.assertFalse(self.model.exists())
        code, text = self.run_model("check")
        self.assertIn("fetch", text)
        self.assertRegex(text, r"合格 +推論サーバー")
        self.fetched()
        self.assert_ready()

    def test_dropped_connection_continues(self) -> None:
        """第4回T11：途中で切れても、受け取ったところから続ける。続きを送れない配布元なら、最初から受け取り直す"""
        name = "tiny-Q8_0.gguf"
        self.distributor.cut = [200_000, 200_000]
        self.assertIn("つなぎ直します", self.fetched("--only", "model"))
        self.assertEqual(self.distributor.asked(name), [None, "bytes=200000-", "bytes=400000-"])
        self.assertIsNone(look(LOCK.model, self.kit.models))
        self.assertEqual((self.model / name).read_bytes(), FILES["model"][name])
        for path in self.model.iterdir():
            path.unlink()
        self.distributor.requests.clear()
        self.distributor.ranges, self.distributor.cut = False, [200_000]
        self.fetched("--only", "model")
        self.assertEqual(self.distributor.asked(name), [None, "bytes=200000-"])
        self.fetched()
        self.assert_ready()

    def test_endless_drops_stop(self) -> None:
        """第4回T11：つなぎ直しても進まなければ止まる。次の実行では、置いてある分を確かめて、続きだけを受け取る"""
        name = "tiny-Q8_0.gguf"
        self.distributor.cut = [250_000, 0, 0, 0]
        text = self.refused("fetch", "--only", "model", expected=("最後まで受け取れませんでした", "まだ使えません"))
        self.assertNotIn("Traceback", text)
        self.assertEqual((self.model / name).stat().st_size, 250_000)
        self.assertEqual(look(LOCK.model, self.kit.models).kind, "unfinished")
        self.assertIn("まだ確かめ終えていない", self.run_model("check", "--offline")[1])
        self.refused("verify", expected=("まだ準備が終わっていません",))
        self.distributor.requests.clear()
        self.assertIn("まで置いてあります", self.fetched())
        self.assertEqual(self.distributor.asked(name), ["bytes=250000-"])
        self.assert_ready()

    def test_stopped_at_any_point(self) -> None:
        """第4回T11：どこで中断しても、完成したものとは扱わない。やり直すと、正しいものだけが残る"""
        real, count, limit = place._Meter.moved_to, 0, 0

        def stop(meter: Any, position: int, moved: int) -> None:
            nonlocal count
            count += 1
            if count == limit:
                raise KeyboardInterrupt
            real(meter, position, moved)

        # 本体の受け取りが1〜7、読み直しが8〜14、画像入力部の受け取りが15、読み直しが16
        with mock.patch.object(place, "_CHUNK", 100_000), mock.patch.object(place._Meter, "moved_to", stop):
            for limit in (1, 4, 7, 8, 14, 15, 16):
                with self.subTest(limit=limit):
                    count = 0
                    code, text = self.run_model("fetch", "--only", "model")
                    self.assertEqual((code, count), (130, limit), text)
                    self.assertIn("中断しました", text)
                    self.assertEqual([*map(without_places, shown_commands(text))], [["fetch", "--only", "model"]])
                    self.assertEqual(look(LOCK.model, self.kit.models).kind, "unfinished")
                    count = -1000
                    self.fetched()
                    self.assert_ready()
                    for path in self.model.iterdir():
                        path.unlink()

    def test_stopped_while_recording(self) -> None:
        """第4回T11：記録を書く途中で止まったものも、完成したものとは扱わない。読み直すだけで使えるようになる"""
        self.fetched()
        data = (self.model / RECORD).read_bytes()
        for left in (b"", data[: len(data) // 2]):
            (self.model / RECORD).write_bytes(left)
            self.refused("check", "--offline", expected=("記録の内容が、固定表と違う", "--repair"))
            self.distributor.requests.clear()
            self.fetched("--repair")
            self.assertEqual([p for p, _ in self.distributor.requests if "/resolve/" in p], [])
            self.assert_ready()

    def test_wrong_content_is_never_ready(self) -> None:
        """第4回T03：受け取ったものの中身が違えば、記録を置かない。次の実行では、最初から受け取り直す"""
        name = "mmproj-tiny.gguf"
        self.distributor.files[name] = bytes(len(FILES["model"][name]))
        self.refused("fetch", "--only", "model", expected=("受け取った mmproj-tiny.gguf が、固定表と一致しません",))
        self.assertFalse((self.model / RECORD).exists())
        self.distributor.files[name] = FILES["model"][name]
        self.distributor.requests.clear()
        self.fetched()
        self.assertEqual(self.distributor.asked(name), [None])
        self.assertEqual(self.distributor.asked("tiny-Q8_0.gguf"), [], "正しく置けているものまで取得し直しています")
        self.assert_ready()

    def test_sizes_that_disagree(self) -> None:
        """第4回T03：配布元が示す大きさが固定表と違えば、受け取らずに止まる"""
        path = self.model / "tiny-Q8_0.gguf"
        self.distributor.files[path.name] += b"x"
        stop = ("送ってくる tiny-Q8_0.gguf が、固定表と一致しません", "取得を止めて")
        text = self.refused("fetch", "--only", "model", expected=(*stop, "固定表は 700,000 バイト、配布元は 700,001 バイト"))
        self.assertEqual(shown_commands(text), [], "配布元が違うのに、やり直しを勧めています")
        self.assertEqual(path.stat().st_size, 0)
        # 続きを頼んだのに、違う位置から送られてきたものも、継ぎ足さない
        self.distributor.files[path.name] = FILES["model"][path.name]
        path.write_bytes(FILES["model"][path.name][:300_000])
        self.distributor.shift = 1
        self.refused("fetch", "--only", "model", expected=(*stop, "頼んだ位置からの続きではありません"))
        self.assertEqual(path.stat().st_size, 300_000)

    def test_read_back_is_what_counts(self) -> None:
        """第4回T11：正しく受け取っても、永続領域から読み直した中身が違えば、完成したものとは扱わない"""
        real = place.drop_cache

        def spoil(path: Path) -> None:
            with path.open("r+b") as file:
                file.write(b"?")
            real(path)

        with mock.patch.object(place, "drop_cache", spoil):
            text = self.refused("fetch", "--only", "server", expected=("永続領域から読み直した", "数分待ってから"))
        # まだ完成していないので、確かめ直し（--repair）ではなく、同じ対象の取得を続ける
        self.assertEqual([*map(without_places, shown_commands(text))], [["fetch", "--only", "server"]])
        self.assertFalse((self.server / RECORD).exists())
        self.fetched()
        self.assert_ready()

    def test_volume_that_cannot_continue(self) -> None:
        """第4回T11：途中から書き足せない保存先では、最初から受け取り直す"""
        name = "tiny-Q8_0.gguf"
        self.model.mkdir(parents=True)
        (self.model / name).write_bytes(FILES["model"][name][:300_000])
        real = Path.open

        def no_append(path: Path, mode: str = "r", *args: Any, **options: Any) -> Any:
            if "a" in mode and path.is_relative_to(self.persistent):
                raise OSError(errno.EOPNOTSUPP, "append is not supported")
            return real(path, mode, *args, **options)

        with mock.patch.object(Path, "open", no_append):
            self.assertIn("途中から書き足せないため", self.fetched())
        self.assertEqual(self.distributor.asked(name), [None])
        self.assert_ready()

    def test_writing_fails(self) -> None:
        """第4回T11：容量不足と書き込みの失敗を、受け取りの失敗と区別して伝える"""
        real = Path.open
        for code, expected in ((errno.ENOSPC, "空きがなくなりました"), (errno.EIO, "書き込めません")):

            def broken(path: Path, mode: str = "r", *args: Any, code: int = code, **options: Any) -> Any:
                file = real(path, mode, *args, **options)
                if "w" in mode and path.name == "tiny-Q8_0.gguf":
                    fails = mock.Mock(wraps=file)
                    fails.write.side_effect = OSError(code, os.strerror(code))
                    return fails
                return file

            with self.subTest(code=code), mock.patch.object(Path, "open", broken):
                self.refused("fetch", "--only", "model", expected=(expected, " fetch --only model を実行してください"))

    # --- 置いた後に変わったもの -------------------------------------------

    def test_changed_after_it_was_verified(self) -> None:
        """第4回T03：記録と合わないものは、自動では直さずに止まる。`--repair` は、違うものだけを取得し直す"""
        self.fetched()
        name = "tiny-Q8_0.gguf"
        for label, change, expected in (
            ("大きさ", lambda: (self.model / name).write_bytes(b"short"), "5 バイト"),
            ("ない", lambda: (self.model / name).unlink(), f"{name} がない"),
        ):
            with self.subTest(label):
                change()
                kept = snapshot(self.persistent)
                self.distributor.requests.clear()
                for command in ("check", "fetch", "verify"):
                    self.refused(command, expected=("いまのファイルと合いません", expected, "fetch --repair"))
                self.assertEqual((snapshot(self.persistent), self.distributor.requests), (kept, []))
                self.fetched("--repair")
                self.assertEqual(self.distributor.asked(name), [None])
                self.assertEqual(self.distributor.asked("mmproj-tiny.gguf"), [])
                self.assert_ready()
        # 2つとも短くなっていても、続きを継ぎ足さず、最初から取得し直す
        for file in FILES["model"]:
            (self.model / file).write_bytes(b"short")
        self.distributor.requests.clear()
        self.fetched("--repair")
        self.assertEqual([self.distributor.asked(file) for file in FILES["model"]], [[None], [None]])
        self.assert_ready()

    def test_content_changed_silently(self) -> None:
        """第4回T03：大きさが同じまま中身が変わったものは、verify で見つかり、`--repair` で直る"""
        self.fetched()
        path = self.server / "llama-b1.tar.gz"
        path.write_bytes(bytes(path.stat().st_size))
        self.assertIsNone(look(LOCK.server, self.kit.models))
        self.refused("verify", expected=("読み直した llama-b1.tar.gz が、固定表と一致しません", "fetch --only server --repair"))
        self.distributor.requests.clear()
        self.fetched("--repair")
        self.assertEqual(self.distributor.asked("llama-b1.tar.gz"), [None])
        self.assertEqual([p for p, _ in self.distributor.requests if "/resolve/" in p], [])
        self.assert_ready()

    def test_repair_of_good_files_changes_nothing(self) -> None:
        """第4回T11：確かめ直して同じなら、ファイルも記録も書き換えない"""
        self.fetched()
        before = snapshot(self.persistent)
        self.fetched("--repair")
        self.assertEqual(snapshot(self.persistent), before)

    # --- 案内どおりに進めたとき（第4回レビューの修正A） ----------------------

    def follow(self, words: list[str]) -> tuple[int, str]:
        """案内に出たコマンドを、場所の指定も並び順も、表示されたとおりに実行する。"""
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            code = cli.main([*words, "--rehearsal"], LOCK, self.distributor.open)
        return code, shown.getvalue()

    def followed(self, words: list[str]) -> None:
        code, text = self.follow(words)
        self.assertEqual(code, 0, text)

    @contextlib.contextmanager
    def target(self, only: str | None) -> Iterator[tuple[str, ...]]:
        """何も取得していない状態から始め、終わったら、使えるのが対象だけで、対象の外は0件だと確かめる。"""
        for folder in (self.server, self.model):
            shutil.rmtree(folder.parent, ignore_errors=True)
        self.distributor.requests.clear()
        with self.subTest(only=only):
            yield ("--only", only) if only else ()
            placed = {path.name for path in self.kit.models.iterdir()} - {"ダミー モデル.safetensors"}
            asked = {path.split("/")[1] for path, _ in self.distributor.requests}
            wanted, hosts = set(), set()
            for name, bundle, places in (
                ("server", LOCK.server, {"api.github.com", "github.com"}),
                ("model", LOCK.model, {"huggingface.co"}),
            ):
                if only in (None, name):
                    self.assertIsNone(look(bundle, self.kit.models))
                    wanted.add(bundle.folder(self.kit.models).parent.name)
                    hosts |= places
            self.assertEqual(placed, wanted, "対象の外のものが、保存先に置かれています")
            self.assertEqual(asked, hosts, "対象の外のものを、配布元に求めています")

    def test_following_the_guidance_after_a_mismatch(self) -> None:
        """第4回修正A：照合が合わないときの案内どおりに進めても、直るのは合わなかった対象だけ（サーバー、モデル、指定なし）"""
        for only, part in MISMATCHES:
            with self.target(only) as given, self.subTest(part=part):
                self.fetched(*given)
                name = self.damage(part).name
                text = self.refused("verify", *given, expected=(f"読み直した {name} が、固定表と一致しません",))
                wait, repair, confirm = shown_commands(text)
                # 指定がなくても、待った後の照合と修復は、合わなかった対象だけ。最後の照合は、最初の範囲の全部
                self.assertEqual(without_places(wait), ["verify", "--only", part])
                self.assertEqual(without_places(repair), ["fetch", "--only", part, "--repair"])
                self.assertEqual(without_places(confirm), ["verify", *given])
                # 待っても変わらなければ、同じ案内が出る。次の案内で直り、もう一度照合すると合う
                code, text = self.follow(wait)
                self.assertEqual((code, shown_commands(text)), (1, [wait, repair, wait]))
                self.followed(repair)
                self.followed(confirm)
                files = [file for id, group in FILES.items() if only in (None, id) for file in group]
                self.assertEqual({file: len(self.distributor.asked(file)) for file in files}, dict.fromkeys(files, 1) | {name: 2})

    def test_following_the_guidance_after_a_dropped_connection(self) -> None:
        """第4回修正A：通信が切れたときの案内どおりに進めると、最初の対象の続きだけを受け取る（サーバー、モデル、指定なし）"""
        for only in TARGETS:
            with self.target(only) as given:
                self.distributor.cut = [48_000, 0, 0, 0]
                text = self.refused("fetch", *given, expected=("最後まで受け取れませんでした",))
                [again] = shown_commands(text)
                # 確かめ直しや、容量の点検を省く指定は、混ざらない
                self.assertEqual(without_places(again), ["fetch", *given])
                self.followed(again)
                first = next(iter(FILES[only or "server"]))
                self.assertEqual(self.distributor.asked(first), [None, *["bytes=48000-"] * 4])

    def test_following_the_guidance_after_a_space_shortage(self) -> None:
        """第4回修正A：空きが足りないときの案内どおりに進めても、取得するのは最初の対象だけ（サーバー、モデル、指定なし）"""
        with mock.patch.object(Machine, "free_bytes", lambda self, path: 10_000):
            for only in TARGETS:
                with self.target(only) as given:
                    for command in ("check", "fetch"):
                        text = self.refused(command, *given, expected=("空きが足りません", "確かめられたときは"))
                        [skip] = shown_commands(text)
                        self.assertEqual(without_places(skip), ["fetch", *given, "--skip-space-check"])
                    self.assertFalse(self.server.parent.exists() or self.model.parent.exists())
                    self.followed(skip)

    def test_guidance_for_the_other_cases_keeps_the_target(self) -> None:
        """第4回修正A：未取得、ファイルがない、接続できない、途中でやめたときの案内も、最初の対象のまま"""

        def unreachable(url: str, headers: dict[str, str]) -> Any:
            raise urllib.error.URLError("timed out")

        for only in TARGETS:
            with self.target(only) as given:

                def shown(text: str, *expected: list[str]) -> None:
                    self.assertEqual([*map(without_places, shown_commands(text))], [*expected])  # noqa: B023

                offline = ["check", *given, "--offline"]
                shown(self.run_model("check", *given)[1], ["fetch", *given])
                shown(self.refused("verify", *given, expected=("まだ準備が終わっていません",)), ["fetch", *given])
                shown(self.refused("check", *given, opener=unreachable, expected=("接続できません",)), offline)
                for asked in (["check", *given], offline, ["fetch", *given], ["fetch", *given, "--repair"], ["verify", *given]):
                    with mock.patch.object(cli.Session, "_look", side_effect=KeyboardInterrupt):
                        code, text = self.run_model(*asked)
                    self.assertEqual(code, 130, text)
                    shown(text, asked)
                self.fetched(*given)
                next((self.model if only == "model" else self.server).glob("*.g*")).unlink()
                for command in ("check", "fetch", "verify"):
                    text = self.refused(command, *given, expected=("いまのファイルと合いません",))
                    shown(text, ["fetch", *given, "--repair"])
                # 確かめ直しを頼まれていたときは、続けるときも外さない
                with mock.patch.object(Machine, "free_bytes", lambda self, path: 10_000):
                    text = self.refused("fetch", *given, "--repair", expected=("空きが足りません",))
                shown(text, ["fetch", *given, "--repair", "--skip-space-check"])
                self.distributor.cut = [20_000, 0, 0, 0]
                text = self.refused("fetch", *given, "--repair", expected=("最後まで受け取れませんでした",))
                shown(text, ["fetch", *given, "--repair"])
                self.followed(*shown_commands(text))

    # --- 照合が合わないときに示す状態（第4回レビューの修正C） ---------------------

    def test_mismatch_is_not_called_usable(self) -> None:
        """第4回修正C：照合が合わない対象を「使える状態」と言わず、起動を控えるように示す（サーバー、モデル、指定なし）"""
        for only, part in MISMATCHES:
            with self.target(only) as given, self.subTest(part=part):
                self.fetched(*given)
                path = self.damage(part)
                text = self.refused("verify", *given, expected=("「起動」は、記録と大きさが合っていれば押せますが、押さないで",))
                self.assertRegex(text, r"次の操作 +1\. 会話AIの起動を控えてください。")
                expected = {LABELS[part]: DIFFERS}
                if only is None:
                    # 先に読むのは推論サーバー。そこで止まれば、モデルはまだ読んでいない
                    expected |= {LABELS["model"]: UNREAD} if part == "server" else {LABELS["server"]: USABLE}
                self.assertEqual(self.states(text), expected)
                # 反映が遅れていただけなら、待った後の照合で一致し、取得し直さずに進める
                path.write_bytes(FILES[part][path.name])
                asked = len(self.distributor.requests)
                wait, _, confirm = shown_commands(text)
                for words in (wait, confirm):
                    code, text = self.follow(words)
                    self.assertEqual(code, 0, text)
                    self.assertIn("すべて、固定表と一致しました。", text)
                self.assertEqual(len(self.distributor.requests), asked)

    def test_verify_changes_nothing(self) -> None:
        """第4回修正C：照合（verify）は、合っても合わなくても何も書き込まず、配布元にも尋ねない（サーバー、モデル、指定なし）"""
        for only, part in MISMATCHES:
            with self.target(only) as given, self.subTest(part=part):
                self.fetched(*given)
                for damaged in (False, True):
                    if damaged:
                        self.damage(part)
                    kept = snapshot(self.persistent), snapshot(self.temporary), len(self.distributor.requests)
                    code, text = self.run_model("verify", *given)
                    self.assertEqual(code, int(damaged), text)
                    now = snapshot(self.persistent), snapshot(self.temporary), len(self.distributor.requests)
                    self.assertEqual(now, kept)

    def test_unfinished_reading_is_not_called_usable(self) -> None:
        """第4回修正C：照合や修復が途中で止まったときも、読み直し終えていない対象を「使える状態」と言わない"""

        def unreachable(url: str, headers: dict[str, str]) -> Any:
            raise urllib.error.URLError("timed out")

        for part, label in LABELS.items():
            with self.target(part) as given:
                self.fetched(*given)
                name = self.damage(part).name
                kept = snapshot(self.persistent)

                def shown(text: str) -> None:
                    self.assertEqual(self.states(text), {label: UNREAD})  # noqa: B023

                # 案内のとおりに修復へ進んだが、配布元につながらない、配布元が違う、別の準備が動いている
                repair = ("fetch", *given, "--repair")
                shown(self.refused(*repair, opener=unreachable, expected=("接続できません",)))
                listed = self.distributor.listed[name]
                self.distributor.listed[name] = {**listed, "sha256": "0" * 64}
                shown(self.refused(*repair, expected=("固定表と一致しません", "取得を止めて")))
                self.distributor.listed[name] = listed
                with (self.area.run / "model.lock").open("a+b") as file:
                    self.assertTrue(try_lock(file))
                    shown(self.refused(*repair, expected=("別のモデルの準備",)))
                # 読み直しの途中で、中断した、読み取れなくなった
                for words in (("verify", *given), repair):
                    with mock.patch.object(place._Meter, "moved_to", side_effect=KeyboardInterrupt):
                        code, text = self.run_model(*words)
                    self.assertEqual(code, 130, text)
                    shown(text)
                    with mock.patch.object(place._Meter, "moved_to", side_effect=OSError(errno.EIO, "I/O error")):
                        shown(self.refused(*words, expected=("読み取れません",)))
                self.assertEqual(snapshot(self.persistent), kept)

    def test_only_what_was_read_is_called_usable(self) -> None:
        """第4回修正C：指定なしで途中まで進んだときは、読み直して一致した方だけを「使える状態」と示す"""
        real = place._Meter.moved_to
        self.fetched()
        # モデルは2ファイル。1つ目が一致していても、2つ目を読み終えるまでは「使える」とは言わない
        for name, data in FILES["model"].items():

            def stop(meter: Any, position: int, moved: int, size: int = len(data)) -> None:
                if meter._total == size:
                    raise KeyboardInterrupt
                real(meter, position, moved)

            for words in (("verify",), ("fetch", "--repair")):
                with self.subTest(name=name, words=words), mock.patch.object(place._Meter, "moved_to", stop):
                    code, text = self.run_model(*words)
                    self.assertEqual(code, 130, text)
                    self.assertEqual(self.states(text), {LABELS["server"]: USABLE, LABELS["model"]: UNREAD})
        # 中身を読み直さない操作では、これまでどおり、記録と大きさで答える
        (self.model / RECORD).unlink()
        self.distributor.status = {"huggingface.co/api": 429}
        text = self.refused("fetch", expected=("応答を断りました（429）",))
        self.assertEqual(self.states(text), {LABELS["server"]: USABLE, LABELS["model"]: NOT_READY})

    # --- ほかの処理との関係 ----------------------------------------------

    def test_two_at_once(self) -> None:
        """第4回T11：同じPodで2つ同時には動かさない。取得の途中でも、復元や起動は妨げない"""
        self.fetched("--only", "server")
        with (self.area.run / "model.lock").open("a+b") as file:
            self.assertTrue(try_lock(file))
            self.refused("fetch", expected=("別のモデルの準備",))
            with self.area.locked():
                pass
        during: list[int] = []
        real = self.distributor.open

        def meanwhile(url: str, headers: dict[str, str]) -> Any:
            if "/resolve/" in url:
                during.append(self.run_command("status")[0])
                with self.area.locked():
                    during.append(0)
            return real(url, headers)

        self.assertEqual(self.run_model("fetch", opener=meanwhile)[0], 0)
        self.assertEqual(set(during), {0})
        self.assert_ready()

    def test_command_in_the_guidance_can_be_copied(self) -> None:
        """案内に出る操作は、そのまま貼り付けて実行できる形にする"""
        text = self.run_model("check", "--offline", entry="/永続 領域/setup/restore.sh")[1]
        [line] = [line for line in text.splitlines() if line.endswith(" fetch")]
        self.assertTrue(line.startswith('  sh "/永続 領域/setup/restore.sh" model --persistent "'), line)


class Distributors(unittest.TestCase):
    """本物の配布元への出口。"""

    def test_only_the_fixed_versions(self) -> None:
        """第4回T03：取得先は、固定したリビジョンとビルドだけ。`main` や `latest` は使わない"""
        lock = load()
        found = source.Source(lock)
        for bundle in (lock.model, lock.server):
            for file in bundle.files:
                url = found.url(bundle, file)
                self.assertTrue(source.allowed(url), url)
                self.assertNotRegex(url, r"/main/|latest")
                self.assertIn(lock.model.revision if bundle is lock.model else "/download/b13368/", url)

    def test_only_known_hosts(self) -> None:
        """第4回T01：決めた配布元にだけ、httpsで接続する。転送された先も確かめる"""
        good = (
            "https://huggingface.co/x", "https://cas-bridge.xethub.hf.co/x", "https://cdn-lfs-us-1.hf.co/x",
            "https://github.com/x", "https://release-assets.githubusercontent.com/x",
        )  # fmt: skip
        bad = (
            "http://huggingface.co/x", "https://huggingface.co.example.com/x", "https://evilhf.co/x",
            "https://user@github.com/x", "https://github.com:8443/x", "file:///etc/passwd", "https://127.0.0.1/x",
            "https://raw.githubusercontent.com/x", "https://rest.runpod.io/x",
        )  # fmt: skip
        for url in good:
            self.assertTrue(source.allowed(url), url)
        for url in bad:
            with self.subTest(url=url):
                self.assertFalse(source.allowed(url))
                with self.assertRaises(urllib.error.URLError):
                    source.open_url(url, {})
                request = urllib.request.Request("https://github.com/x")
                with self.assertRaises(urllib.error.URLError):
                    source.SafeRedirect().redirect_request(request, None, 302, "", {}, url)
        request = urllib.request.Request("https://github.com/x", headers={"Range": "bytes=5-"})
        moved = source.SafeRedirect().redirect_request(request, None, 302, "", {}, good[-1])
        self.assertEqual(moved.get_header("Range"), "bytes=5-", "転送された先で、続きからの指定が消えています")

    def imports(self, path: Path) -> set[str]:
        found = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                found.add(node.module or "")
        return found

    def test_network_and_writing_are_in_one_place(self) -> None:
        """第4回T01：外部と通信するのは source.py だけ。鍵やトークン、環境変数は読まず、外の命令も動かさない"""
        for path in SETUP.glob("*.py"):
            text, found = path.read_text(encoding="utf-8"), self.imports(path)
            with self.subTest(file=path.name):
                network = {name for name in found if name.split(".")[0] in ("urllib", "http", "ssl", "socket")}
                self.assertEqual(bool(network), path.name == "source.py", network)
                self.assertFalse(found & {"subprocess", "ctypes", "importlib", "pickle", "multiprocessing"})
                self.assertNotRegex(text, r"environ|getenv|Authorization|\btoken\b|os\.(?:system|rename|replace|chmod|link)|shutil")
                self.assertNotRegex(text, r"/workspace|/opt/ai|runpodctl|graphql|api\.runpod")

    def test_every_problem_is_complete(self) -> None:
        """第4回T03：どの失敗にも、工程、原因、次の操作が日本語で書いてあり、案内のコマンドは、最初の対象のまま実際に使える"""
        samples = {
            "path": Path("場所"), "folder": Path("場所"), "error": OSError(5, "I/O error"), "details": ["理由"],
            "needed": 10**9, "free": 1, "status": 403,
        }  # fmt: skip
        places = ("--persistent", "/永続 領域", "--temporary", "/一時 領域", "--volume-id", "abcd", "--entry", "/入 口/restore.sh")
        sessions = {
            only: cli.Session(cli._parse([*places, *(("--only", only) if only else ())]), LOCK, source.open_url)
            for only in TARGETS
        }
        codes = []
        for name, function in inspect.getmembers(problems, inspect.isfunction):
            wanted = inspect.signature(function)
            if wanted.return_annotation is not Problem:
                continue
            with self.subTest(problem=name):
                problem = function(*(samples.get(parameter, "見本") for parameter in wanted.parameters))
                codes.append(problem.code)
                self.assertRegex(problem.cause + problem.stage, JAPANESE)
                self.assertTrue(problem.next)
                for line in problem.next:
                    self.assertNotIn("{me}", line, "取得する対象が抜けます。{fetch} などを使ってください")
                    for only, session in sessions.items():
                        text = session._guide(line)
                        self.assertNotRegex(text, r"[{}]|。。|、。")
                        self.assertTrue(text.endswith("。"), text)
                        commands = shown_commands(text)
                        # 本物の読み取りに渡して、使えない操作や項目がないことと、対象が同じことを確かめる
                        self.assertEqual([cli._parse(words).only for words in commands], [only] * len(re.findall(r"\{", line)))
        self.assertGreater(len(codes), 15)
        self.assertEqual(len(codes), len(set(codes)))

    def test_wrong_options(self) -> None:
        """第4回T03：使うモデルや取得先は指定できない。操作に合わない項目も断る"""
        places = ("--persistent", "x", "--temporary", "y", "--volume-id", "abcd")
        for words, expected in (
            (("fetch",), "--persistent, --temporary, --volume-id がありません"),
            (("download", *places), "操作に「download」はありません"),
            (("fetch", *places, "--revision", "main"), "は使えません"),
            (("fetch", *places, "--only", "music"), "--onlyに「music」はありません"),
            (("fetch", *places, "--offline"), "--offline を付けられるのは、check のときです"),
            (("check", *places, "--repair"), "--repair を付けられるのは、fetch のときです"),
            (("check", "--persistent", "x", "--temporary", "y", "--volume-id", "$(id)"), "識別番号の形ではありません"),
        ):
            shown = io.StringIO()
            with self.subTest(words=words), contextlib.redirect_stderr(shown), self.assertRaises(SystemExit) as caught:
                cli.main(list(words))
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(expected, shown.getvalue())


if __name__ == "__main__":
    unittest.main()
