"""実モデルとの会話の上限。

画面の説明、サーバーの検査、推論サーバーの起動引数で、同じ値を使う。
"""

from dataclasses import dataclass
from typing import Any

MIB = 1024 * 1024

# 推論サーバーの文脈枠（-c）。基本指示、定型の区切り、履歴、画像、入力、返答を、すべて合わせた量
CONTEXT_TOKENS = 8192


@dataclass(frozen=True)
class ImageLimits:
    """添付画像の上限。"""

    count: int = 4
    # 1枚の大きさと、1回の質問に添える画像の合計
    file_bytes: int = 8 * MIB
    request_bytes: int = 16 * MIB
    # 展開した後の大きさ。小さなファイルでも、展開すると巨大になる画像を防ぐ
    file_pixels: int = 16_000_000
    request_pixels: int = 50_000_000
    side: int = 16_384
    # 一時保管の合計。送る前の画像と、いまの会話で使っている画像を合わせて数える。
    # 会話の画像は返答のたびに推論サーバーへ渡すため、その受け取りの上限（100 MiB）にも収める
    held_bytes: int = 64 * MIB
    # 送信されないまま残った画像を捨てるまでの秒数
    keep_seconds: int = 600

    def describe(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "file_bytes": self.file_bytes,
            "request_bytes": self.request_bytes,
            "text": self.text,
        }

    @property
    def text(self) -> str:
        """画面に出す、実際の制限。"""
        return (
            f"JPEG・PNG、{self.count}枚まで。"
            f"1枚 {self.file_bytes // MIB} MiB・{_pixels(self.file_pixels)}まで、"
            f"合計 {self.request_bytes // MIB} MiB・{_pixels(self.request_pixels)}まで。"
        )


def _pixels(value: int) -> str:
    return f"{value // 10_000:,}万画素"


IMAGES = ImageLimits()
