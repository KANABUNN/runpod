"""起動や点検をやめる理由。日本語の説明は、core/failures.py が組み立てる。"""

from typing import Any

from ...core.limits import MIB
from ..base import ServiceProblem


class Trouble(Exception):
    """確かめた事実を添えて、先へ進まない。"""

    def __init__(self, code: str, raw: str | None = None, /, **facts: Any) -> None:
        super().__init__(code)
        self.problem = ServiceProblem(code, facts, raw)


class Abandoned(Exception):
    """利用者が終了を選んだので、途中でやめる。"""


def mib(value: int) -> int:
    """バイト数を、切り上げた MiB にする。"""
    return -(-value // MIB)
