"""動かしているPCやコンテナーについて、OSから読み取る事実。

試験では、このクラスだけを差し替えて、容量不足やマウントの有無を再現する。
"""

import os
import platform
import re
import shutil
import socket
import sys
from pathlib import Path

HOST = "127.0.0.1"
_TARGETS = {("Linux", "x86_64"): "linux-x86_64", ("Windows", "AMD64"): "windows-amd64"}
# Windowsで長いパスが無効なときの、ファイル名の上限
WINDOWS_PATH_LIMIT = 259


class Machine:
    def __init__(self, simulated_free: int | None = None) -> None:
        # 予行演習で、容量不足のときの案内を確かめるための、見せかけの空き容量
        self.simulated_free = simulated_free

    @property
    def target(self) -> str | None:
        """一覧表に書く、環境の名前。対応していなければ None。"""
        return _TARGETS.get((platform.system(), platform.machine()))

    @property
    def description(self) -> str:
        return f"{platform.system()} {platform.machine()}"

    @property
    def python(self) -> tuple[str, str]:
        """この復元処理を動かしているPythonの版と、場所。"""
        return platform.python_version(), sys.executable

    @property
    def glibc(self) -> tuple[int, ...] | None:
        """Linuxの基本ライブラリの版。Windowsや、glibcを使わないLinuxでは None。"""
        try:
            found = re.fullmatch(r"glibc (\d+)\.(\d+).*", os.confstr("CS_GNU_LIBC_VERSION") or "")
        except (AttributeError, ValueError, OSError):
            return None
        return (int(found.group(1)), int(found.group(2))) if found else None

    @property
    def path_limit(self) -> int | None:
        """ファイル名の長さの上限。長いパスを使える設定なら None。"""
        if os.name != "nt":
            return None
        import winreg

        try:
            place = r"SYSTEM\CurrentControlSet\Control\FileSystem"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, place) as key:
                enabled = winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
        except OSError:
            enabled = False
        return None if enabled else WINDOWS_PATH_LIMIT

    def free_bytes(self, path: Path) -> int:
        """空き容量。まだないフォルダーなら、1つ上で調べる。"""
        if self.simulated_free is not None:
            return self.simulated_free
        return shutil.disk_usage(path if path.exists() else path.parent).free

    def mounted(self, path: Path) -> str | None:
        """`path` にマウントされているものの種類。普通のフォルダーなら None。"""
        try:
            lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        except OSError:
            return None
        place = os.path.realpath(path)
        kind = None
        for line in lines:
            left, _, right = line.partition(" - ")
            # 空白などは \040 のような8進数で書かれている。同じ場所に重ねると、後の行が有効になる
            name = re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1), 8)), left.split()[4])
            if name == place:
                kind = right.split()[0]
        return kind

    def port_is_free(self, port: int) -> bool:
        with socket.socket() as probe:
            if exclusive := getattr(socket, "SO_EXCLUSIVEADDRUSE", None):
                probe.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            else:
                # 終了したばかりの処理が使っていた番号は、すぐに使える
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((HOST, port))
            except OSError:
                return False
        return True
