"""模擬Podが返すデモデータ。生成AIは使わず、同梱のサンプルと定型文を返す。"""

import json
import struct
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from ...core.forms import SAMPLE_OUTPUT, SCORE, InputFile, JobRequest, shorten

DATA_DIR = Path(__file__).resolve().parents[2] / "demo_data"

MIME = {
    ".png": "image/png",
    ".wav": "audio/wav",
    ".musicxml": "application/vnd.recordare.musicxml+xml",
    ".md": "text/markdown; charset=utf-8",
    ".zip": "application/zip",
}

GREETINGS = ("こんにちは", "おはよう", "こんばんは", "はじめまして", "もしもし")

# 声質の候補ごとの確認音。文章や参考音声で指定したときは、どれにも当てはめず同じ音を使う
VOICE_ASSETS = {
    "female_calm": "voice_middle.wav",
    "female_bright": "voice_high.wav",
    "male_calm": "voice_low.wav",
    "male_young": "voice_middle.wav",
    "narrator": "voice_low.wav",
}
VOICE_ASSET_OTHER = "voice_middle.wav"


@dataclass(frozen=True)
class Sample:
    """処理の結果として一覧に並べる1ファイル分のデモデータ。"""

    label: str
    media: str
    asset: Path
    preview: dict[str, Any] | None = None


@dataclass
class ChatMessage:
    id: str
    role: str
    text: str
    at: datetime
    attachments: tuple[InputFile, ...] = ()
    job: str | None = None
    # "done"、"writing"（返答の途中）、"failed"
    state: str = "done"


@lru_cache(maxsize=32)
def read_asset(path: Path) -> bytes:
    return path.read_bytes()


@lru_cache(maxsize=1)
def score_preview() -> dict[str, Any]:
    return json.loads((DATA_DIR / "score" / "score_01.json").read_text(encoding="utf-8"))


def _pick(text: str, count: int) -> int:
    """同じ入力なら同じサンプルになるように選ぶ。"""
    return sum(map(ord, text)) % count


def sample_for(request: JobRequest) -> Sample | None:
    """結果として見せる見本。詳細設定の値は、どれを見せるかに影響しない。

    見本のない形式を選んだ採譜だけは None を返す。別の形式の見本で代用しない。
    """
    params = request.params
    match request.kind:
        case "speech":
            asset = DATA_DIR / "audio" / VOICE_ASSETS.get(params["voice"], VOICE_ASSET_OTHER)
            return Sample("読み上げ", "audio", asset)
        case "generate":
            number = _pick(params["prompt"], 2) + 1
            asset = DATA_DIR / "images" / f"{params['size']}_{number}.png"
            return Sample("画像", "image", asset, image_size(asset))
        case "edit":
            number = _pick(params["prompt"], 2) + 1
            asset = DATA_DIR / "images" / f"edited_{number}.png"
            return Sample("画像編集", "image", asset, image_size(asset))
        case "song":
            number = _pick(params["description"], 2) + 1
            return Sample("楽曲", "audio", DATA_DIR / "audio" / f"music_{number}.wav")
        case "transcribe":
            if params["output"] != SAMPLE_OUTPUT:
                return None
            asset = DATA_DIR / "score" / "score_01.musicxml"
            return Sample("採譜", "score", asset, score_preview())
    raise ValueError(f"サンプルのない処理です: {request.kind}")


def no_sample_note(request: JobRequest) -> str:
    chosen = SCORE.find("output").show(request.params)
    return (
        f"「{chosen}」は、選択の確認だけで終わりました。"
        "この試作版には見本がないため、受け取るファイルはありません。"
    )


def image_size(asset: Path) -> dict[str, int]:
    """PNGの先頭にある縦横の大きさ。画面が、読み込む前から表示枠を確保するために使う。"""
    width, height = struct.unpack(">II", read_asset(asset)[16:24])
    return {"width": width, "height": height}


def chat_reply(message: str, images: tuple[InputFile, ...], turn: int) -> str:
    note = "これは画面の動きを確かめるための、デモの定型文です。"
    if images:
        names = "、".join(f"「{image.name}」" for image in images)
        return (
            f"画像{names}を受け取った想定の返答です。\n\n"
            "実機では、写っているものや文字、全体の雰囲気を日本語で説明します。"
            "この試作版は画像の中身を読み取っていないため、内容の説明はできません。\n\n"
            f"{note}"
        )
    if any(word in message for word in GREETINGS):
        return (
            "こんにちは。ご相談の内容を入力してください。\n\n"
            "文章の相談、要約、翻訳、画像の説明などを想定しています。"
            "下の欄に続けて入力すると、やり取りが積み重なる様子を確認できます。\n\n"
            f"{note}"
        )
    quoted = shorten(message, 24)
    replies = (
        f"「{quoted}」ですね。\n\n"
        "実機につなぐと、ここに Gemma 4 31B IT の返答が少しずつ表示されます。"
        "返答の途中でも、画面の上部で利用料金とAIの状態を確認できます。\n\n"
        f"{note}",
        f"「{quoted}」について、続けてお答えする想定です。\n\n"
        "・実機では、ここまでのやり取りを踏まえて返答します\n"
        "・長い返答は、このように改行や箇条書きで表示します\n"
        "・会話の履歴は、Podを停止すると一時領域から消えます\n\n"
        f"{note}",
    )
    return replies[turn % len(replies)]


def conversation_markdown(messages: list[ChatMessage]) -> str:
    lines = ["# 会話履歴（デモ結果）", "", "架空のデータです。実際のAIの返答ではありません。", ""]
    for message in messages:
        speaker = "あなた" if message.role == "user" else "会話AI（デモ結果）"
        lines += [f"## {speaker}　{message.at:%Y-%m-%d %H:%M:%S}", ""]
        lines += [f"- 添付：{a.name}（{a.size:,}バイト）" for a in message.attachments]
        if message.attachments:
            lines.append("")
        lines += [message.text, ""]
    return "\n".join(lines)
