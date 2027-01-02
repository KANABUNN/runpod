"""会話の履歴と、推論サーバーへ渡す依頼の組み立て。

履歴には、最後まで受け取れた返答と、その質問を、対にして残す。中断や失敗の断片は混ぜない。
画像は、添えた質問の中に1度だけ入れる。メモリーにだけ持ち、「新しい会話」で手放す。
"""

import base64
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .images import Image


@dataclass(frozen=True)
class Question:
    text: str
    images: tuple[Image, ...]


@dataclass(frozen=True)
class Turn:
    """成功した質問と返答の対。"""

    question: Question
    reply: str


@dataclass
class Conversation:
    """いまの会話。推測できない番号を付け、古い画面からの送信と取り違えない。"""

    id: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    turns: list[Turn] = field(default_factory=list)

    @property
    def images(self) -> list[Image]:
        return [image for turn in self.turns for image in turn.question.images]


def image_bytes(images: Iterable[Image]) -> int:
    """持っている画像の合計。同じ画像を2か所から指していても、1度だけ数える。"""
    return sum(image.size for image in {id(image): image for image in images}.values())


def _user(question: Question) -> dict[str, Any]:
    """画像を選んだ順に並べ、その後ろに本文を置く。"""
    if not question.images:
        return {"role": "user", "content": question.text}
    parts: list[dict[str, Any]] = [
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:{image.mime};base64,{base64.b64encode(image.data).decode('ascii')}"
            },
        }
        for image in question.images
    ]
    if question.text:
        parts.append({"type": "text", "text": question.text})
    return {"role": "user", "content": parts}


def build_messages(system: str, turns: Iterable[Turn], question: Question) -> list[dict[str, Any]]:
    """最新の基本指示を先頭に1度だけ置き、履歴、質問の順に並べる。"""
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    for turn in turns:
        messages.append(_user(turn.question))
        messages.append({"role": "assistant", "content": turn.reply})
    messages.append(_user(question))
    return messages


def question_of(values: Mapping[str, Any]) -> Question:
    return Question(values["message"], tuple(values["images"]))


def build_request(model: str, values: Mapping[str, Any], turns: Iterable[Turn]) -> dict[str, Any]:
    """返答を頼む内容。画面にある設定だけが効くよう、画面にない絞り込み（min_p）は0にして止める。"""
    return {
        "model": model,
        "messages": build_messages(values["system"], turns, question_of(values)),
        "temperature": values["temperature"],
        "top_p": values["top_p"],
        "top_k": values["top_k"],
        "min_p": 0,
        "max_tokens": values["max_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
