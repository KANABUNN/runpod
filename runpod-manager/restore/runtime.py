"""復元した版の中の、実行に使うファイルの場所と、起動する処理へ渡す環境変数。"""

import os
from pathlib import Path

from .area import Area
from .kit import RESTORER

# 推論サーバーの展開先。版の中に置くと、この版で動かしたものを、ほかの処理と取り違えずに終わらせられる
INFERENCE = "inference"
# 起動する処理へ引き継ぐ環境変数。ここにないものは渡さない。RunpodのPodには認証情報の入った
# 環境変数が自動で付くことがあり、JupyterLabで開いたノートブックから読めてしまうため
_KEPT = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TZ",
    "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES",
    # Windowsのプログラムが動くために必要なもの
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERNAME",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
}  # fmt: skip


class Runtime:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.prefix = folder / "python"
        self.python = self.prefix / ("python.exe" if os.name == "nt" else "bin/python3")
        self.manager = folder / "manager"
        self.japanese = folder / "japanese"
        self.fonts = self.japanese / "fonts"
        self.fonts_conf = self.japanese / "fonts.conf"
        # JupyterLabの既定の設定を置く場所。利用者の設定は、これより優先される
        self.lab_defaults = self.prefix / "share" / "jupyter" / "lab" / "settings"
        self.restorer = folder / RESTORER
        self.inference = folder / INFERENCE


def base_environment() -> dict[str, str]:
    """引き継ぐ環境変数と、日本語を正しく扱うための設定。"""
    kept = {name: value for name, value in os.environ.items() if name.upper() in _KEPT}
    japanese = {"PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1"}
    if os.name != "nt":
        # C.UTF-8 は、日本語の言語データがないコンテナーにもある。画面の言語はこの値では変わらない
        japanese["LANG"] = "C.UTF-8"
    return {**kept, **japanese}


def lab_environment(area: Area, runtime: Runtime) -> dict[str, str]:
    """JupyterLabが読み書きする場所を、すべて一時領域の中にする。個人用の設定には触れない。"""
    places = {
        "JUPYTER_CONFIG_DIR": "config",
        "JUPYTER_DATA_DIR": "data",
        "JUPYTER_RUNTIME_DIR": "runtime",
        "JUPYTERLAB_SETTINGS_DIR": "settings",
        "JUPYTERLAB_WORKSPACES_DIR": "workspaces",
        "IPYTHONDIR": "ipython",
    }
    environment = base_environment()
    environment |= {name: str(area.jupyter / folder) for name, folder in places.items()}
    if os.name != "nt":
        environment["FONTCONFIG_FILE"] = str(runtime.fonts_conf)
        environment["XDG_CACHE_HOME"] = str(area.jupyter / "cache")
    return environment
