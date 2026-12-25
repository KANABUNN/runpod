"""各AIの入力項目。画面とAPIで同じ定義を使い、決めた項目以外は受け付けない。"""

from dataclasses import dataclass, field
from typing import Any

MAX_FILE_NAME = 255
MAX_FILE_SIZE = 50 * 1024**3


class InvalidInput(ValueError):
    """入力内容の誤り。メッセージはそのまま画面に出す。"""


@dataclass(frozen=True)
class Choice:
    value: str
    label: str


@dataclass(frozen=True)
class InputFile:
    """選ばれたファイルの名前とサイズ。中身は受け取らない。"""

    name: str
    size: int


@dataclass(frozen=True)
class JobRequest:
    service: str
    kind: str
    title: str
    # ログ用の説明。入力文そのものは含めない
    log_label: str
    params: dict[str, Any] = field(default_factory=dict)


VOICES = (
    Choice("female_calm", "落ち着いた女性"),
    Choice("female_bright", "明るい女性"),
    Choice("male_calm", "落ち着いた男性"),
    Choice("male_young", "若い男性"),
    Choice("narrator", "ナレーター"),
)

STYLES = (
    Choice("normal", "ふつう"),
    Choice("happy", "うれしそうに"),
    Choice("sad", "悲しそうに"),
    Choice("gentle", "やさしく"),
    Choice("whisper", "ささやくように"),
    Choice("strong", "力強く"),
)

IMAGE_SIZES = (
    Choice("landscape", "横長（1216 × 832）"),
    Choice("square", "正方形（1024 × 1024）"),
    Choice("portrait", "縦長（832 × 1216）"),
)

LIMITS = {
    "chat_message": 4000,
    "chat_images": 4,
    "tts_text": 1000,
    "image_prompt": 1000,
    "music_description": 500,
    "music_lyrics": 3000,
}


def label_of(choices: tuple[Choice, ...], value: str) -> str:
    return next(c.label for c in choices if c.value == value)


def shorten(text: str, limit: int = 18) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def parse_file(value: Any, label: str) -> InputFile:
    if not isinstance(value, dict) or set(value) != {"name", "size"}:
        raise InvalidInput(f"{label}を選んでください。")
    name, size = value["name"], value["size"]
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_FILE_NAME:
        raise InvalidInput(f"{label}の名前を読み取れませんでした。")
    if any(ch in name for ch in "/\\\0"):
        raise InvalidInput(f"{label}はファイル名だけで指定してください。")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_FILE_SIZE:
        raise InvalidInput(f"{label}のサイズを読み取れませんでした。")
    return InputFile(name, size)


def _text(params: dict[str, Any], key: str, label: str, limit: int, *, required: bool) -> str:
    value = params.get(key, "")
    if not isinstance(value, str):
        raise InvalidInput(f"{label}は文字で入力してください。")
    if required and not value.strip():
        raise InvalidInput(f"{label}を入力してください。")
    if len(value) > limit:
        raise InvalidInput(f"{label}は{limit:,}文字以内で入力してください。")
    return value


def _choice(params: dict[str, Any], key: str, label: str, choices: tuple[Choice, ...]) -> str:
    value = params.get(key)
    if value not in {c.value for c in choices}:
        raise InvalidInput(f"{label}を選んでください。")
    return value


def _only(params: dict[str, Any], allowed: set[str]) -> None:
    unknown = set(params) - allowed
    if unknown:
        raise InvalidInput("対応していない入力項目が含まれています。")


def _chat(params: dict[str, Any]) -> JobRequest:
    _only(params, {"message", "images"})
    images_raw = params.get("images", [])
    if not isinstance(images_raw, list) or len(images_raw) > LIMITS["chat_images"]:
        raise InvalidInput(f"画像は{LIMITS['chat_images']}枚まで添付できます。")
    images = [parse_file(item, "添付画像") for item in images_raw]
    message = _text(params, "message", "メッセージ", LIMITS["chat_message"], required=not images)
    label = f"会話への返答（入力 {len(message)}文字"
    label += f"、添付 {len(images)}件）" if images else "）"
    return JobRequest(
        "chat", "reply", "会話への返答", label, {"message": message, "images": images}
    )


def _tts(params: dict[str, Any]) -> JobRequest:
    _only(params, {"text", "voice", "style"})
    text = _text(params, "text", "本文", LIMITS["tts_text"], required=True)
    voice = _choice(params, "voice", "声質", VOICES)
    style = _choice(params, "style", "話し方", STYLES)
    return JobRequest(
        "tts",
        "speech",
        f"読み上げ「{shorten(text)}」",
        f"読み上げ（本文 {len(text)}文字、{label_of(VOICES, voice)}、{label_of(STYLES, style)}）",
        {"text": text, "voice": voice, "style": style},
    )


def _image(params: dict[str, Any]) -> JobRequest:
    _only(params, {"mode", "prompt", "size", "source"})
    mode = params.get("mode")
    if mode == "new":
        prompt = _text(params, "prompt", "作りたい画像の説明", LIMITS["image_prompt"], required=True)
        size = _choice(params, "size", "画像の形", IMAGE_SIZES)
        return JobRequest(
            "image",
            "generate",
            f"画像生成「{shorten(prompt)}」",
            f"画像生成（説明 {len(prompt)}文字、{label_of(IMAGE_SIZES, size)}）",
            {"prompt": prompt, "size": size},
        )
    if mode == "edit":
        source = parse_file(params.get("source"), "編集する画像")
        prompt = _text(params, "prompt", "編集の指示", LIMITS["image_prompt"], required=True)
        return JobRequest(
            "image",
            "edit",
            f"画像編集「{source.name}」",
            f"画像編集（{source.name}、指示 {len(prompt)}文字）",
            {"prompt": prompt, "source": source},
        )
    raise InvalidInput("「新規生成」か「編集」を選んでください。")


def _music(params: dict[str, Any]) -> JobRequest:
    _only(params, {"description", "lyrics"})
    description = _text(
        params, "description", "曲の説明", LIMITS["music_description"], required=True
    )
    lyrics = _text(params, "lyrics", "歌詞", LIMITS["music_lyrics"], required=False)
    return JobRequest(
        "music",
        "song",
        f"楽曲「{shorten(description)}」",
        f"楽曲（説明 {len(description)}文字、歌詞 {len(lyrics)}文字）",
        {"description": description, "lyrics": lyrics},
    )


def _score(params: dict[str, Any]) -> JobRequest:
    _only(params, {"source"})
    source = parse_file(params.get("source"), "採譜する音声ファイル")
    return JobRequest(
        "score",
        "transcribe",
        f"採譜「{source.name}」",
        f"採譜（{source.name}）",
        {"source": source},
    )


_PARSERS = {"chat": _chat, "tts": _tts, "image": _image, "music": _music, "score": _score}


def parse_job(service: str, params: Any) -> JobRequest:
    if service not in _PARSERS:
        raise InvalidInput("用途の指定が正しくありません。")
    if not isinstance(params, dict):
        raise InvalidInput("入力内容の形式が正しくありません。")
    return _PARSERS[service](params)
