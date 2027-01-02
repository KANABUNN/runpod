"""子プロセスの起動と終了。外のプログラムを動かすのは、このファイルだけ。

動かすのは、推論サーバー（llama-server）と、GPUの状態を読む nvidia-smi だけ。引数は配列で渡し、
シェルを通さない。環境変数は、下の一覧にあるものだけを渡す。

推論サーバーの出力はファイルに残さず、終わりの方だけをメモリーに持つ。利用者の文章が届くように
なった後は、出力そのものは捨て、決めた失敗の印だけを残す。
"""

import os
import re
import subprocess
import threading
from collections import deque
from collections.abc import Sequence
from pathlib import Path

# ここにないもの（推論サーバーの設定を変えるもの、鍵やトークンの入っていることのあるもの）は渡さない
_KEPT = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
    "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES", "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER",
    # Windowsでの模擬試験に要る
    "SYSTEMROOT", "TEMP", "TMP",
)  # fmt: skip

_LINES = 60
_LINE_LENGTH = 300
_LAYERS = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
# 利用可能になった後に残す印。利用者の文章が混ざらないよう、一致した決まり文句だけを残す
_MARKS = re.compile(
    r"(?i)out of memory|failed to allocate|failed to decode|failed to process image"
    r"|CUDA error|GGML_ASSERT|std::bad_alloc|terminate called|segmentation fault"
)
_CONTROL = re.compile(r"\x1b\[[0-9;]*m|[\x00-\x08\x0b-\x1f\x7f]")
# Windowsでの模擬試験で、命令のたびに黒い画面を開かない
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def environment(libraries: Path | None = None) -> dict[str, str]:
    """子プロセスに渡す環境変数。`libraries` は、一緒に配られたライブラリの置き場所。"""
    found = {name: value for name in _KEPT if (value := os.environ.get(name)) is not None}
    if libraries is not None:
        found["LD_LIBRARY_PATH"] = os.pathsep.join(
            [str(libraries), *filter(None, [os.environ.get("LD_LIBRARY_PATH")])]
        )
    return found


def read_once(command: Sequence[str], timeout: float) -> str | None:
    """短い命令を実行し、出力を返す。実行できない、失敗した、時間切れなら None。"""
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment(),
            timeout=timeout,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


class Output:
    """推論サーバーの出力。"""

    def __init__(self, hidden: str) -> None:
        self._hidden = hidden
        self._lock = threading.Lock()
        self._lines: deque[str] = deque(maxlen=_LINES)
        self._quiet = False
        # GPUに載った層の数と、全体の層の数
        self.layers: tuple[int, int] | None = None

    def add(self, line: str) -> None:
        line = _CONTROL.sub("", line).rstrip()
        if not line:
            return
        if found := _LAYERS.search(line):
            self.layers = (int(found[1]), int(found[2]))
        with self._lock:
            if self._quiet:
                marks = " / ".join(dict.fromkeys(_MARKS.findall(line)))
                if marks and (not self._lines or self._lines[-1] != marks):
                    self._lines.append(marks)
            else:
                self._lines.append(line.replace(self._hidden, "***")[:_LINE_LENGTH])

    def quiet(self) -> None:
        """利用者の文章を送る前に呼ぶ。ここまでの出力を捨て、以後は印だけを残す。"""
        with self._lock:
            self._lines.clear()
            self._quiet = True

    def text(self) -> str | None:
        with self._lock:
            return "\n".join(self._lines) or None


class Child:
    """この画面が起動した推論サーバー。プロセスの番号ではなく、起動したときの控えで扱う。"""

    def __init__(self, command: Sequence[str], folder: Path, hidden: str) -> None:
        self.output = Output(hidden)
        # 端末の Ctrl+C が直接届かないよう、管理画面とは別の組にする。終了は、管理画面が順に行う
        self._process = subprocess.Popen(
            command,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=environment(folder),
            start_new_session=os.name == "posix",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | _NO_WINDOW,
        )
        self._reader = threading.Thread(target=self._read, name="server-output", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        with self._process.stdout as stream:
            # 改行のないまま続く出力でも、メモリーを使い切らない
            while line := stream.readline(4096):
                self.output.add(line.decode("utf-8", "replace"))

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def code(self) -> int | None:
        """終了コード。動いていれば None。"""
        return self._process.poll()

    @property
    def alive(self) -> bool:
        return self.code is None

    def wait(self, seconds: float) -> bool:
        """終わるまで待ち、終わったかを返す。"""
        try:
            self._process.wait(seconds)
        except subprocess.TimeoutExpired:
            return False
        # 最後の出力まで読み終える
        self._reader.join(1.0)
        return True

    def ask_to_stop(self) -> None:
        """終了を頼む（SIGTERM）。推論サーバーは、後片付けをしてから終わる。"""
        self._process.terminate()

    def kill(self) -> None:
        self._process.kill()
