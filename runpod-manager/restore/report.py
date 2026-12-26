"""進み具合の表示と、記録。"""

import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .area import write_json
from .problems import Problem

OK = "合格"
NG = "不合格"
NOTE = "注意"
# 本物の代わりに、決めた値や普通のフォルダーを使った
SIMULATED = "模擬"
# 確かめる手段がなく、確かめていない
UNKNOWN = "未確認"

KEPT_RECORDS = 20


@dataclass(frozen=True)
class Finding:
    """点検や確認の結果1件。"""

    label: str
    result: str
    detail: str


def pad(text: str, width: int) -> str:
    """全角を2文字分として、幅をそろえる。"""
    used = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    return text + " " * max(0, width - used)


def explain(problem: Problem, effects: Iterable[str], remedies: Iterable[str]) -> None:
    """失敗した工程、原因、影響、次の操作を表示する。"""
    rows = (
        ("失敗した工程", [problem.stage]),
        ("原因", [problem.cause]),
        ("影響", effects),
        ("次の操作", [f"{number}. {line}" for number, line in enumerate(remedies, 1)]),
        ("原文", problem.raw.splitlines()[-30:]),
    )
    print("\n中止しました。")
    for title, lines in rows:
        for line in lines:
            print(f"  {pad(title, 14)}{line}")
            title = ""


class Report:
    def __init__(self, command: str, say: Callable[..., None] = print) -> None:
        self.say = say
        self.command = command
        self.started = datetime.now().astimezone()
        self._clock = time.perf_counter()
        self.findings: list[Finding] = []
        self.steps: list[tuple[str, float]] = []
        self.facts: dict[str, Any] = {}
        # いま行っていること。想定していない失敗の説明に使う
        self.stage = command

    def heading(self, text: str) -> None:
        self.stage = text
        self.say(f"\n{text}", flush=True)

    def found(self, label: str, result: str, detail: str) -> None:
        self.findings.append(Finding(label, result, detail))
        self.say(f"  {pad(result, 10)}{pad(label, 28)}{detail}", flush=True)

    @contextmanager
    def step(self, label: str) -> Iterator[None]:
        """1つの工程。かかった時間を表示して残す。"""
        self.stage = label
        self.say(f"  {pad(label, 38)}", end="", flush=True)
        started = time.perf_counter()
        try:
            yield
        except BaseException:
            self.say("中止", flush=True)
            raise
        seconds = time.perf_counter() - started
        self.steps.append((label, seconds))
        self.say(f"{seconds:6.1f}秒", flush=True)

    @property
    def seconds(self) -> float:
        return time.perf_counter() - self._clock

    def record(self, result: str, **more: Any) -> dict[str, Any]:
        return {
            "command": self.command,
            "started_at": self.started.isoformat(timespec="seconds"),
            "result": result,
            "seconds": round(self.seconds, 2),
            "steps": [{"name": name, "seconds": round(seconds, 2)} for name, seconds in self.steps],
            "findings": [asdict(finding) for finding in self.findings],
            **self.facts,
            **more,
        }

    def save(self, logs: Path, result: str, **more: Any) -> None:
        """記録を残す。書けなくても、本来の結果は変えない。"""
        try:
            write_json(logs / f"restore-{self.started:%Y%m%d-%H%M%S}.json", self.record(result, **more))
            for old in sorted(logs.glob("restore-*.json"), reverse=True)[KEPT_RECORDS:]:
                old.unlink()
        except OSError:
            pass
