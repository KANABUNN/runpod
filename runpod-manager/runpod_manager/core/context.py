"""文脈枠に収まるかの判断。

使う量は推論サーバーが数えた値だけを使い、文字数から見積もらない。収まらないときは、
何も削らずに断り、利用者が選べる直し方を伝える。
"""

from dataclasses import dataclass

from .fields import InvalidInput
from .forms import CHAT

_LIMIT = CHAT.find("max_tokens")


@dataclass(frozen=True)
class ContextUse:
    """1回の質問で使う量（トークン）。"""

    window: int
    # 基本指示、定型の区切り、これまでの会話、画像、今回の入力
    input: int
    # 返答の長さの上限
    reply: int
    # 先に生成している返答が、会話に加わる分の上限
    waiting: int = 0
    images: int = 0
    turns: int = 0

    @property
    def fits(self) -> bool:
        return self.input + self.waiting + self.reply <= self.window

    def check(self) -> None:
        if not self.fits:
            raise InvalidInput(self._guide(), "max_tokens" if self._room >= _LIMIT.low else None)

    @property
    def _room(self) -> int:
        """返答に使える残り。"""
        return self.window - self.input - self.waiting

    def _guide(self) -> str:
        inside = "基本指示、これまでの会話、画像、今回の入力" if self.turns else "基本指示、画像、今回の入力"
        cause = (
            f"文脈枠（{self.window:,}トークン）に収まらないため、送っていません。"
            f"{inside}で{self.input:,}トークン、返答の長さの上限が{self.reply:,}トークンです。"
        )
        if self.waiting:
            cause += f"いま生成している返答も、最大で{self.waiting:,}トークン加わります。"
        ways = []
        if self._room >= _LIMIT.low:
            ways.append(f"詳細設定の「{_LIMIT.label}」を{self._room:,}以下に下げる")
        if self.waiting:
            ways.append("いまの返答が終わってから送る")
        if self.images:
            ways.append("添える画像を減らす")
        if self.turns:
            ways.append("「新しい会話」で、これまでの会話を終わりにする")
        if not ways:
            ways.append("メッセージか基本指示を短くする")
        return f"{cause}次のどれかを行ってください：{'、'.join(ways)}。会話や画像を、自動で削ることはありません。"
