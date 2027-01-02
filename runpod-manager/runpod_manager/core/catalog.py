"""画面に並べる5つの用途。モデル名・IDは配布元の表記のまま扱う。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class AiSpec:
    id: str
    name: str
    summary: str
    model: str
    model_id: str
    runtime: str
    open_label: str
    storage_gb: float


CATALOG: tuple[AiSpec, ...] = (
    AiSpec(
        id="chat",
        name="会話・画像認識",
        summary="日本語で会話する。画像の内容を説明してもらう。",
        model="Gemma 4 31B IT（Q8_0）",
        model_id="ggml-org/gemma-4-31B-it-GGUF",
        runtime="llama-server（llama.cpp v1.2.0）",
        open_label="会話画面を開く",
        storage_gb=33.8,
    ),
    AiSpec(
        id="tts",
        name="音声読み上げ",
        summary="文章を、感情を込めた日本語の音声にする。",
        model="Irodori-TTS v5 Small",
        model_id="Aratako/Irodori-TTS-v5-Small",
        runtime="Irodori-TTS-Server",
        open_label="読み上げ画面を開く",
        storage_gb=5.2,
    ),
    AiSpec(
        id="image",
        name="画像生成・編集",
        summary="写真やイラストを作る。手元の画像を編集する。",
        model="Qwen-Image-2.1（BF16）",
        model_id="Comfy-Org/Qwen-Image-2.1",
        runtime="ComfyUI",
        open_label="画像生成画面を開く",
        storage_gb=32.4,
    ),
    AiSpec(
        id="music",
        name="楽曲",
        summary="曲の説明と歌詞から、歌入りの楽曲を作る。",
        model="ACE Music v1 Flash",
        model_id="ACE-Music/ACE-Music-V1-Flash",
        runtime="ACE Music 公式画面",
        open_label="楽曲画面を開く",
        storage_gb=10.6,
    ),
    AiSpec(
        id="score",
        name="採譜",
        summary="音声ファイルのメロディを譜面にする。",
        model="SheetSage2 ＋ MERT-v2-FullSong",
        model_id="m-a-p/SheetSage2",
        runtime="専用のPython環境",
        open_label="採譜画面を開く",
        storage_gb=2.7,
    ),
)

SPECS: dict[str, AiSpec] = {spec.id: spec for spec in CATALOG}


def ai_name(service_id: str) -> str:
    return SPECS[service_id].name
