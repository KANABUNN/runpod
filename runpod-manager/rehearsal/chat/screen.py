"""会話の模擬試験を、画面で試す。`python -m rehearsal chat` から使う。

実モデル用の画面を、代わりの推論サーバーにつないで動かす。モデルもGPUも要らず、外部には接続しない。
"""

import tempfile
from pathlib import Path

from runpod_manager.modes import Mode
from runpod_manager.web import launcher

from . import build

PORT = 8796

# 人が見て分かる速さにする
_PACE = {"load_seconds": 6.0, "first_seconds": 1.5, "piece_seconds": 0.05}

# 試せる場面。（説明、代わりの推論サーバーの振る舞い）
CASES = {
    "normal": ("ふつうに返答する", {}),
    "not-installed": ("モデルが未導入", {}),
    "gpu-short": ("GPUの空きが足りず、起動できない", {"vram_before": 40000}),
    "start-failed": (
        "起動の途中で終了する",
        {"exit_code": 1, "exit_line": "ggml_cuda: out of memory"},
    ),
    "cut": ("返答の途中で、接続が切れる", {"reply": "cut", "break_after": 12}),
    "length": ("返答が、長さの上限に達する", {"reply": "length"}),
}


def run(folder: Path, case: str, port: int) -> int:
    """このウィンドウで動かす。Ctrl+C で終えるまで戻らない。

    使う場所は、`folder` の中に毎回新しく作り、終わったらそれだけを消す。もとからあるものには触れない。
    """
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="chat-", dir=folder, ignore_cleanup_errors=True) as name:
        own = Path(name)
        place = build(own, **{**_PACE, **CASES[case][1]})
        print(f"場面： {CASES[case][0]}（{case}）")
        return launcher.serve(
            port,
            open_page=True,
            settings_dir=own / "settings",
            mode=Mode.GEMMA,
            connection=launcher.Connection(
                models=own / "nothing" if case == "not-installed" else None,
                work=own / "inference",
                rehearsal=place,
            ),
            port_option="--chat-port",
        )
