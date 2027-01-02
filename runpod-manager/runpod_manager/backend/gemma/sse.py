"""推論サーバーが少しずつ送ってくる返答（Server-Sent Events）を読む。

通信の区切りは、文字や行の途中にも来る。1行がそろうまでバイトのままためておくので、
日本語の途中で分かれていても文字化けしない。
"""

import json
from dataclasses import dataclass, field
from typing import Any

# 1行がこれより長ければ、読み取れない応答とみなす
MAX_LINE = 1024 * 1024


class Unreadable(Exception):
    """決めた形の応答ではない。中身は、記録にも画面にも出さない。"""


class EventReader:
    """届いたバイト列から、`data:` の内容を1件ずつ取り出す。"""

    def __init__(self) -> None:
        self._rest = b""
        self._data: list[str] = []
        self._after_return = False

    def feed(self, chunk: bytes) -> list[str]:
        """1件分がそろったものだけを返す。"""
        if self._after_return and chunk.startswith(b"\n"):
            chunk = chunk[1:]  # \r\n の、\n だけが次に届いた
            self._after_return = False
        if chunk:
            self._after_return = chunk.endswith(b"\r")
        text = (self._rest + chunk).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        *lines, self._rest = text.split(b"\n")
        if len(self._rest) > MAX_LINE:
            raise Unreadable
        events = []
        for line in lines:
            if not line:
                if self._data:
                    events.append("\n".join(self._data))
                    self._data = []
                continue
            # 「:」で始まる行は、接続を保つための合図
            name, _, value = line.partition(b":")
            if name == b"data":
                try:
                    self._data.append(value.removeprefix(b" ").decode("utf-8"))
                except UnicodeDecodeError:
                    raise Unreadable from None
        return events


@dataclass
class Reply:
    """受け取っている途中の返答。"""

    text: str = ""
    # 推論サーバーが知らせた終わり方。"stop"（書き終えた）、"length"（長さの上限に達した）など
    finish: str | None = None
    # 送信の終わりの印（[DONE]）が届いた
    ended: bool = False
    # 途中で知らせてきた失敗の種類。説明の文には入力の一部が入ることがあるため、受け取らない
    error: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    _reader: EventReader = field(default_factory=EventReader, repr=False)

    def feed(self, chunk: bytes) -> bool:
        """届いた分を反映し、文字が増えたかを返す。"""
        before = len(self.text)
        for event in self._reader.feed(chunk):
            if self.ended or self.error:
                break  # 終わりの後に届いたものは使わない
            if event.strip() == "[DONE]":
                self.ended = True
            else:
                self._take(event)
        return len(self.text) > before

    def _take(self, event: str) -> None:
        try:
            row = json.loads(event)
            if not isinstance(row, dict):
                raise Unreadable
            if "error" in row:
                error = row["error"]
                kind = error.get("type") if isinstance(error, dict) else None
                self.error = kind if isinstance(kind, str) and kind.isidentifier() else "unknown"
                return
            self._numbers(row)
            choices = row.get("choices") or []
            if not choices:
                return  # 使った量だけの知らせ
            [choice] = choices
            # reasoning_content（考えている途中の内容）は、読まずに捨てる
            content = (choice.get("delta") or {}).get("content")
            if content is not None:
                # 終わりを知らせた後に、文章の続きが来ることはない。空の文字列だけは、終わりと並んで届くことがある
                if not isinstance(content, str) or (content and self.finish is not None):
                    raise Unreadable
                self.text += content
            finish = choice.get("finish_reason")
            if finish is not None:
                self.finish = str(finish)
        except (ValueError, TypeError, AttributeError, RecursionError):
            raise Unreadable from None

    def _numbers(self, row: dict[str, Any]) -> None:
        for name, kept in (("usage", self.usage), ("timings", self.timings)):
            found = row.get(name)
            if isinstance(found, dict):
                kept.update({k: v for k, v in found.items() if type(v) in (int, float)})
