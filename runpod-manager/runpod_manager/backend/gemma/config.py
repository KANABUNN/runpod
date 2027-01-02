"""実モデルの会話の構成。起動するときに決まり、画面や要求からは変えられない。"""

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from model_lock import Lock, load, parse

from ...core.limits import CONTEXT_TOKENS
from .client import HOST
from .install import PROGRAM, folder_of
from .problems import mib

ALIAS = "gemma4-local"
PORT = 8080
_REHEARSAL = "rehearsal.json"


@dataclass(frozen=True)
class Waits:
    """待つ時間の上限と間隔（秒）。"""

    # 点検。配布物の照合と展開を含む
    prepare: float = 900
    # モデルの読み込み。保存先によっては、読み出しだけで十数分かかることがある
    launch: float = 1800
    respond: float = 120
    shutdown: float = 60
    vram_release: float = 60
    # 中断を頼んでから、推論サーバーが止まったと確かめるまで
    interrupt: float = 45
    # 終了を頼んでから、強制的に止めるまで
    grace: float = 25
    # 返答の最初の文字まで（画像と入力の読み取りを含む）と、その後に文字が増えない時間
    first: float = 300
    silence: float = 120
    # 短い問い合わせと、トークン数の計数（画像の前処理を含む）
    answer: float = 10
    count: float = 60
    # 利用可能になった後、応答がないことを許す時間
    lost: float = 30
    # 確かめる間隔
    poll: float = 0.5
    watch: float = 5


@dataclass(frozen=True)
class Config:
    lock: Lock
    # 永続領域の models/。None は、指定されていないことを表す
    models: Path | None
    # 推論サーバーを展開する、一時領域の場所
    work: Path
    port: int = PORT
    waits: Waits = field(default_factory=Waits)
    # GPUに載ったとみなすための目安（MiB）。モデル本体と、画像入力部を含めた合計
    body_mib: int = 0
    files_mib: int = 0
    gpu_command: tuple[str, ...] = ("nvidia-smi",)
    # 模擬試験のときだけ、推論サーバーの代わりになる試験用の命令を動かすために使う
    rehearsal: bool = False
    runner: tuple[str, ...] = ()

    # 読み込みの後に使う分（文脈枠、画像、計算）の見込み
    SPARE_MIB = 2048
    # 増えた量が、モデル本体のこの割合に届かなければ、GPUに載ったとはみなさない
    GROWTH = 0.9
    # 終了した後に、起動前との差として許す量
    SLACK_MIB = 256

    @property
    def needed_mib(self) -> int:
        """起動する前に要る、VRAMの空き。"""
        return self.files_mib + self.SPARE_MIB


def standard(models: Path | None, work: Path) -> Config:
    """実機の構成。固定した表のものだけを使う。"""
    lock = load()
    return Config(lock, models, work, body_mib=mib(lock.body.bytes), files_mib=mib(lock.model.bytes))


def rehearsal(folder: Path, models: Path, work: Path) -> Config:
    """模擬試験の構成。小さな代わりのファイルと、試験用の推論サーバーを使う。"""
    table: dict[str, Any] = json.loads((folder / _REHEARSAL).read_bytes())
    python = (sys.executable, "-I")
    return Config(
        parse(json.dumps(table["lock"]).encode("utf-8")),
        models,
        work,
        port=int(table["port"]),
        waits=Waits(**{name: float(value) for name, value in table["waits"].items()}),
        body_mib=int(table["body_mib"]),
        files_mib=int(table["files_mib"]),
        gpu_command=(*python, str(folder / "nvidia-smi.py")),
        rehearsal=True,
        runner=python,
    )


def server_command(config: Config, key_file: Path) -> list[str]:
    """推論サーバーの起動引数。文字列につながず、配列のまま渡す。"""
    assert config.models is not None
    lock, model = config.lock, config.lock.model.folder(config.models)
    return [
        *config.runner,
        str(folder_of(lock, config.work) / PROGRAM),
        "-m", str(model / lock.body.name),
        "--mmproj", str(model / lock.projector.name),
        "-ngl", "all",
        "-c", str(CONTEXT_TOKENS),
        "-np", "1",
        "--host", HOST,
        "--port", str(config.port),
        "--alias", ALIAS,
        "--no-webui",
        "--reasoning", "off",
        "--api-key-file", str(key_file),
        # ここから下は、依頼された引数に加えたもの。外へ取りに行かせず、終えた会話をメモリーに残させない。
        # モデルは、先頭から順に読ませる。初期値（mmap）は、ネットワーク上の永続領域では使えないことがある
        "--offline",
        "--cache-ram", "0",
        "--load-mode", "none",
    ]  # fmt: skip
