"""推論サーバーの点検、起動、見張り、終了。

時間のかかることは、1本の流れ（control）が順に行う。頼む側（画面の操作）は待たされず、
`reading()` で、いまの状態を受け取る。終了を頼まれたら、点検や読み込みの途中でもやめる。

扱うのは、ここで起動した子プロセスだけ。同じ名前の別のプロセスや、ポートを使っている相手には触れない。
"""

import os
import platform
import queue
import secrets
import shutil
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import model_lock

from ...core.limits import CONTEXT_TOKENS
from ..base import ServiceProblem, ServiceReading
from .client import Client, NoAnswer, Refused, port_is_free
from .config import ALIAS, Config, server_command
from .gpu import Gpu, GpuMeter
from .install import folder_of, gap_trouble, is_unpacked, unpack
from .problems import Abandoned, Trouble
from .process import Child

SERVICE = "chat"
# 未導入のときに、置かれたかを調べ直す間隔（秒）
_LOOK_AGAIN = 30.0


class Supervisor:
    def __init__(self, config: Config, meter: GpuMeter) -> None:
        self._config = config
        self._meter = meter
        self._lock = threading.Lock()
        self._missing = self._look()
        self._looked_at = time.monotonic()
        self._problem: ServiceProblem | None = None
        self._prepared = self._loaded = self._ready = False
        self._child: Child | None = None
        self._client: Client | None = None
        # 起動前のVRAMの使用量。空いたことを確かめ終えるまで覚えておく
        self._before: Gpu | None = None
        self._report: str | None = None
        self._checked = 0.0
        self._answered_at = 0.0
        # いま進めていることを、やめさせる合図
        self._abandon = threading.Event()
        self._closing = False
        self._commands: queue.SimpleQueue[tuple[Callable[..., None], threading.Event]] = (
            queue.SimpleQueue()
        )
        self._thread = threading.Thread(target=self._control, name="supervisor", daemon=True)
        self._thread.start()

    # --- 頼む（すぐに戻る） ---------------------------------------------

    def prepare(self) -> None:
        self._request(self._do_prepare)

    def launch(self) -> None:
        self._request(self._do_launch)

    def stop(self) -> None:
        self._request(self._do_stop)

    def _request(self, work: Callable[[threading.Event], None]) -> None:
        with self._lock:
            if self._closing:
                return  # 開いたままの画面から届いた要求で、片付けを取り消さない
            self._closing = work == self._do_close
            self._abandon.set()
            self._abandon = threading.Event()
            self._problem = self._report = None
            self._ready = False
            if work != self._do_launch:
                self._prepared = False
            self._commands.put((work, self._abandon))

    def report_stuck(self, seconds: float) -> None:
        """中断したのに、生成が終わらない。次の生成を始めさせない。"""
        with self._lock:
            if self._ready and self._problem is None:
                self._problem = ServiceProblem("INTERRUPT", {"seconds": seconds})

    def close(self) -> None:
        """管理画面を終えるときに呼ぶ。子プロセスを残さないよう、終わるまで待つ。"""
        self._request(self._do_close)
        self._thread.join(self._config.waits.grace + 15)

    # --- いまの状態 -----------------------------------------------------

    @property
    def alive(self) -> bool:
        child = self._child
        return child is not None and child.alive

    def client(self) -> Client | None:
        """会話を頼める相手。利用可能なときだけ返す。"""
        with self._lock:
            return self._client if self._ready and self._problem is None and self.alive else None

    def reading(self) -> ServiceReading:
        with self._lock:
            child, alive = self._child, self.alive
            if self._ready and child is not None and not alive and self._problem is None:
                child.wait(1.0)  # 終わる間際の出力まで読む。理由は、そこに出ることが多い
                self._problem = ServiceProblem("DIED", {"code": child.code}, child.output.text())
            return ServiceReading(
                id=SERVICE,
                installed=self._missing is None,
                process_running=alive,
                loaded=alive and self._loaded,
                responding=alive and self._ready and self._problem is None,
                crashed=False,
                raw=child.output.text() if child is not None else None,
                missing=self._missing,
                problem=self._problem,
                prepared=self._prepared,
                vram_released=self._before is None,
                report=self._report,
            )

    # --- 進める --------------------------------------------------------

    def _control(self) -> None:
        while True:
            try:
                work, abandon = self._commands.get(timeout=self._config.waits.poll)
            except queue.Empty:
                self._watch()
                continue
            if abandon.is_set():
                continue  # 始める前に、次の要求が届いた
            try:
                work(abandon)
            except Abandoned:
                pass
            except Trouble as trouble:
                self._settle(abandon, trouble.problem)
            except Exception as error:
                traceback.print_exc()
                self._settle(abandon, ServiceProblem("CANNOT_RUN", raw=type(error).__name__))
            if work == self._do_close:
                return

    def _settle(self, abandon: threading.Event, problem: ServiceProblem) -> None:
        with self._lock:
            # やめるよう言われた後に見つかった問題は、次の手順に持ち込まない
            if not abandon.is_set():
                self._problem = problem

    @staticmethod
    def _go_on(abandon: threading.Event) -> None:
        if abandon.is_set():
            raise Abandoned

    # --- 点検 -----------------------------------------------------------

    def _look(self) -> ServiceProblem | None:
        """置いてあるファイルの記録と大きさを確かめる。足りなければ、その理由。"""
        config = self._config
        if config.models is None:
            return ServiceProblem("FILES", {"what": "model", "kind": "not_given"})
        for what, bundle in (("model", config.lock.model), ("server", config.lock.server)):
            gap = model_lock.inspect(bundle, config.models)
            if gap is not None:
                return gap_trouble(what, gap).problem
        return None

    def _do_prepare(self, abandon: threading.Event) -> None:
        config, started = self._config, time.monotonic()
        if not config.rehearsal and not (
            sys.platform == "linux" and platform.machine() in ("x86_64", "AMD64")
        ):
            raise Trouble("PLATFORM")
        missing = self._look()
        with self._lock:
            self._missing = missing
        if missing is not None:
            raise Trouble(missing.code, **missing.facts)
        assert config.models is not None
        unpacked = is_unpacked(config.lock, config.work)
        if not unpacked:
            unpack(config.lock, config.models, config.work, lambda: self._go_on(abandon))
        self._go_on(abandon)
        gpu = self._meter.measure()
        if gpu is None:
            raise Trouble("GPU_UNREADABLE")
        if gpu.free_mib < config.needed_mib:
            raise Trouble(
                "GPU_SHORT",
                needed_mib=config.needed_mib,
                free_mib=gpu.free_mib,
                total_mib=gpu.total_mib,
            )
        self._check_port()
        with self._lock:
            self._go_on(abandon)
            self._checked = time.monotonic() - started
            self._prepared = True

    def _check_port(self) -> None:
        if not port_is_free(self._config.port):
            raise Trouble("PORT", port=self._config.port)

    # --- 起動 -----------------------------------------------------------

    def _do_launch(self, abandon: threading.Event) -> None:
        config, started = self._config, time.monotonic()
        before = self._meter.measure()
        if before is None:
            raise Trouble("GPU_UNREADABLE")
        self._check_port()
        self._go_on(abandon)
        key = secrets.token_urlsafe(32)
        folder = self._make_key(key)
        try:
            try:
                child = Child(
                    server_command(config, folder / "key"), folder_of(config.lock, config.work), key
                )
            except OSError as error:
                raise Trouble("CANNOT_RUN", f"{type(error).__name__}: {error.strerror}") from None
            client = Client(config.port, key)
            with self._lock:
                self._child, self._client, self._before = child, client, before
                self._loaded = False
            self._meter.busy = True
            self._wait_for_load(client, child, folder, started, abandon)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        loading = time.monotonic() - started
        with self._lock:
            self._loaded = True
        after = self._confirm(client, child, before)
        # ここから先の出力には、利用者の文章が関わる。起動の記録は捨て、以後は失敗の印だけを残す
        layers = child.output.layers
        child.output.quiet()
        with self._lock:
            self._go_on(abandon)
            self._answered_at = time.monotonic()
            self._report = (
                f"点検 {self._checked:.1f}秒、モデルの読み込み {loading:.1f}秒。"
                f"VRAM {before.used_mib:,} → {after.used_mib:,} MiB"
                f"（{after.used_mib - before.used_mib:+,} MiB）。"
                + (f"GPUに載った層 {layers[0]}/{layers[1]}。" if layers else "")
            )
            self._ready = True

    def _make_key(self, key: str) -> Path:
        """一時鍵を、この利用者だけが読める場所に置く。推論サーバーが読み終えたら消す。"""
        for left in self._config.work.glob("run-*"):
            # 管理画面が強制終了されたときの残り。ポートが空いているので、使っているものはない
            shutil.rmtree(left, ignore_errors=True)
        folder = self._config.work / f"run-{secrets.token_hex(8)}"
        folder.mkdir(mode=0o700, parents=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(folder / "key", flags, 0o600), "w", encoding="ascii") as file:
            file.write(key + "\n")
        return folder

    def _wait_for_load(
        self, client: Client, child: Child, folder: Path, started: float, abandon: threading.Event
    ) -> None:
        """`/health` が 503 の間は読込中。200 になるまで待つ。上限の時間は、手順の側で数える。"""
        waits = self._config.waits
        while True:
            if not child.alive:
                child.wait(1.0)
                raise Trouble("EXITED", child.output.text(), code=child.code)
            status = client.health(waits.answer)
            if status is not None:
                # 応答があれば、起動引数は読み終えている
                shutil.rmtree(folder, ignore_errors=True)
            if status == 200:
                return
            if status not in (None, 503):
                raise Trouble("ANSWER", path="/health")
            # 長い読み込みの間に、細かく尋ね続けない
            if abandon.wait(waits.poll if time.monotonic() - started < 30 else 4 * waits.poll):
                raise Abandoned

    def _confirm(self, client: Client, child: Child, before: Gpu) -> Gpu:
        """応答しているのが、いま起動した、決めた構成のものかを確かめる。"""
        config, port = self._config, self._config.port
        try:
            client.ask("/v1/models", timeout=config.waits.answer, key=secrets.token_urlsafe(32))
        except Refused as answer:
            if answer.status != 401:
                raise Trouble("ANSWER", path="/v1/models") from None
        except NoAnswer:
            raise Trouble("ANSWER", path="/v1/models") from None
        else:
            raise Trouble("NOT_OURS", port=port)
        models, props = self._ask(client, "/v1/models"), self._ask(client, "/props")
        try:
            [model] = models["data"]
            alias, context = str(model["id"]), int(model["meta"]["n_ctx"])
            build, slots = str(props["build_info"]), int(props["total_slots"])
            vision = bool(props["modalities"]["vision"])
        except (LookupError, TypeError, ValueError):
            raise Trouble("ANSWER", path="/v1/models、/props") from None
        if alias != ALIAS:
            raise Trouble("ALIAS", found=_name(alias), wanted=ALIAS)
        if not config.lock.is_this_server(build):
            lock = config.lock
            wanted = f"{lock.server_build}-{lock.server.revision[:8]}"
            raise Trouble("SERVER_DIFFERENT", found=_name(build), wanted=wanted)
        if not vision:
            raise Trouble("NO_VISION")
        if context != CONTEXT_TOKENS or slots != 1:
            raise Trouble("CONTEXT", found=context, wanted=CONTEXT_TOKENS)
        # 中断した後に、止まったことを確かめる手段が使えるか
        self._ask(client, "/slots")
        after = self._meter.measure()
        if not child.alive:
            child.wait(1.0)
            raise Trouble("EXITED", child.output.text(), code=child.code)
        if after is None:
            raise Trouble("VRAM_UNKNOWN", child.output.text())
        grown, wanted_mib = after.used_mib - before.used_mib, round(config.body_mib * config.GROWTH)
        if grown < wanted_mib:
            raise Trouble(
                "GPU_NOT_USED", child.output.text(), grown_mib=grown, wanted_mib=wanted_mib
            )
        return after

    def _ask(self, client: Client, path: str) -> Any:
        try:
            return client.ask(path, timeout=self._config.waits.answer)
        except Refused as answer:
            if answer.status == 401:
                raise Trouble("KEY_REFUSED", port=self._config.port) from None
            raise Trouble("ANSWER", path=path) from None
        except NoAnswer:
            raise Trouble("ANSWER", path=path) from None

    # --- 見張り ---------------------------------------------------------

    def _watch(self) -> None:
        now = time.monotonic()
        with self._lock:
            client = self._client if self._ready and self._problem is None else None
            idle = self._child is None
        if client is not None:
            if now - self._answered_at < self._config.waits.watch:
                return
            if client.health(self._config.waits.answer) == 200:
                self._answered_at = time.monotonic()
            elif now - self._answered_at >= self._config.waits.lost:
                with self._lock:
                    if self._ready and self._problem is None and self.alive:
                        facts = {"seconds": self._config.waits.lost}
                        self._problem = ServiceProblem("SILENT", facts)
        elif idle and self._missing is not None and now - self._looked_at >= _LOOK_AGAIN:
            # 別の端末でモデルの準備を終えたら、画面を開いたままでも使えるようにする
            missing, self._looked_at = self._look(), now
            with self._lock:
                self._missing = missing

    # --- 終了 -----------------------------------------------------------

    def _do_stop(self, abandon: threading.Event) -> None:
        config, child, before = self._config, self._child, self._before
        last = self._meter.latest
        notes = []
        if child is not None:
            if self._end(child):
                notes.append("時間内に終わらなかったため、強制的に止めました。")
            if child.alive:
                return  # 終わらない。手順の側が、時間切れとして伝える
        with self._lock:
            self._child = self._client = None
            self._loaded = False
        if before is None:
            return  # 起動していないので、空けるものがない
        notes.append(
            f"ポート {config.port} の解放を確かめました。"
            if self._port_freed(abandon)
            else f"ポート {config.port} は、まだ使われています。ほかの処理が使っている可能性があります。"
        )
        while True:
            now = self._meter.measure()
            if now is not None and now.used_mib <= before.used_mib + config.SLACK_MIB:
                break
            if abandon.wait(2 * config.waits.poll):
                raise Abandoned
        self._meter.busy = False
        used = f"{last.used_mib:,} → " if last is not None else ""
        notes.append(f"VRAM {used}{now.used_mib:,} MiB（起動前は {before.used_mib:,} MiB）。")
        with self._lock:
            self._go_on(abandon)
            self._before = None
            self._report = "".join(notes)

    def _end(self, child: Child) -> bool:
        """子プロセスを終わらせ、強制したかを返す。"""
        if child.alive:
            child.ask_to_stop()
            if not child.wait(self._config.waits.grace):
                child.kill()
                child.wait(5.0)
                return True
        return False

    def _port_freed(self, abandon: threading.Event) -> bool:
        for _ in range(10):
            if port_is_free(self._config.port):
                return True
            if abandon.wait(self._config.waits.poll):
                raise Abandoned
        return False

    def _do_close(self, _abandon: threading.Event) -> None:
        if self._child is not None:
            self._end(self._child)


def _name(value: str) -> str:
    """相手が名乗った名前。画面に出すので、長さと文字を限る。"""
    return "".join(c if c.isprintable() else "?" for c in value[:60])
