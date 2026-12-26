"""動いている処理を、番号（PID）の使い回しと取り違えずに扱う。

終了させてよいのは、一時領域の中の実行ファイルで動いている処理だけ。番号が同じでも、
起動した時刻か実行ファイルの場所が違えば、別のソフトとして扱う。
"""

import os
import signal
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    _kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, wintypes.LPDWORD,
    )  # fmt: skip
    _kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
    _kernel.K32EnumProcesses.argtypes = (wintypes.LPDWORD, wintypes.DWORD, wintypes.LPDWORD)
    _QUERY = 0x1000  # 状態と実行ファイルの名前だけを読む権限
    _STILL_ACTIVE = 259

    def _look(pid: int) -> tuple[str, str] | None:
        """実行ファイルと、起動した時刻。動いていないか、読む権限がなければ None。"""
        # 番号は32ビット。外れた値を渡すと、別の番号とみなされてしまう
        handle = _kernel.OpenProcess(_QUERY, False, pid) if 0 < pid < 2**32 else None
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not _kernel.GetExitCodeProcess(handle, code) or code.value != _STILL_ACTIVE:
                return None
            length = wintypes.DWORD(32768)
            name = ctypes.create_unicode_buffer(length.value)
            times = [wintypes.FILETIME() for _ in range(4)]
            if not _kernel.QueryFullProcessImageNameW(handle, 0, name, length):
                return None
            if not _kernel.GetProcessTimes(handle, *times):
                return None
            return name.value, str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)
        finally:
            _kernel.CloseHandle(handle)

    def _all() -> list[int]:
        count = 4096
        while True:
            found = (wintypes.DWORD * count)()
            used = wintypes.DWORD()
            if not _kernel.K32EnumProcesses(found, ctypes.sizeof(found), used):
                return []
            if used.value < ctypes.sizeof(found):
                return list(found[: used.value // ctypes.sizeof(wintypes.DWORD)])
            count *= 2

else:

    def _look(pid: int) -> tuple[str, str] | None:
        """実行ファイルと、起動した時刻。動いていないか、読む権限がなければ None。"""
        try:
            path = os.readlink(f"/proc/{pid}/exe")
            # かっこの中の名前には空白が入ることがあるため、その後ろから数える
            fields = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()
        except OSError:
            return None
        return None if fields[0] in ("Z", "X") else (path, fields[19])

    def _all() -> list[int]:
        return [int(name) for name in os.listdir("/proc") if name.isdecimal()]


def started(pid: int) -> str | None:
    """起動した時刻（OSの内部の値）。動いていなければ None。"""
    found = _look(pid)
    return found[1] if found else None


def alive(pid: int, start: str) -> bool:
    """その番号の処理が、記録したときと同じ処理のまま動いているか。"""
    return started(pid) == start


def running_in(folder: Path) -> list[int]:
    """`folder` の中の実行ファイルで動いている処理。自分自身と、自分を呼び出した処理は除く。"""
    inside = os.path.normcase(os.path.join(os.path.realpath(folder), ""))
    mine = {os.getpid(), os.getppid()}
    return [
        pid
        for pid in _all()
        if pid not in mine
        and (found := _look(pid))
        and os.path.normcase(os.path.realpath(found[0])).startswith(inside)
    ]


def spawn(command: Sequence[str | Path], *, cwd: Path, env: dict[str, str], log: Path) -> subprocess.Popen:
    """この処理が終わったあとも動き続ける処理として起動する。出力は `log` へ書く。"""
    options: dict[str, object] = {"start_new_session": True}
    if os.name == "nt":
        # 画面のない窓を持たせる。呼び出し元の窓を閉じても終わらず、子の処理も窓を出さない
        options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    with log.open("wb") as output:
        return subprocess.Popen(
            [str(part) for part in command],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            **options,
        )


def wait_until_gone(pid: int, start: str, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while alive(pid, start):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def terminate(pid: int, start: str, seconds: float = 5) -> bool:
    """終了させる。頼んでも終わらなければ、強制的に終了させる。"""
    for kind in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        if not alive(pid, start):
            return True
        try:
            os.kill(pid, kind)
        except OSError:
            pass  # 調べてから終わらせるまでの間に、自分で終わった
        if wait_until_gone(pid, start, seconds):
            return True
    return False
