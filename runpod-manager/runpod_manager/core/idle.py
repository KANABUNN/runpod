"""アイドル停止の判定。

操作がない時間が期限に達したら予告を出し、予告時間が過ぎたら停止を求める。
保留条件が1つでもある間は停止へ進まない。保留条件がなくなったら、
その時点から数え直す（処理が終わった直後や再接続の直後に急に止めないため）。
"""

from dataclasses import dataclass
from enum import StrEnum

_EPS = 1e-6


@dataclass(frozen=True)
class IdleRules:
    enabled: bool = False
    idle_minutes: int = 15
    notice_minutes: int = 2
    extend_minutes: int = 30


@dataclass(frozen=True)
class Hold:
    """停止を保留する理由。"""

    code: str
    label: str


class IdlePhase(StrEnum):
    DISABLED = "disabled"
    INACTIVE = "inactive"
    COUNTING = "counting"
    HELD = "held"
    NOTICE = "notice"


class IdleEvent(StrEnum):
    NOTICE = "notice"
    NOTICE_WITHDRAWN = "notice_withdrawn"
    OVERDUE_HELD = "overdue_held"
    STOP = "stop"


@dataclass(frozen=True)
class IdleStatus:
    phase: IdlePhase
    idle_seconds: float
    seconds_to_notice: float | None
    seconds_to_stop: float | None
    overdue: bool
    extended: bool
    holds: tuple[Hold, ...]


class IdleWatcher:
    def __init__(self, now: float = 0.0) -> None:
        self._counting_from = now
        self._extended_until: float | None = None
        self._notice_since: float | None = None
        self._was_held = False
        self._overdue_reported = False

    # --- 利用者の操作 -------------------------------------------------

    def restart(self, now: float) -> None:
        """操作があった、または停止を取り消した。0から数え直す。"""
        self._counting_from = now
        self._notice_since = None
        self._overdue_reported = False

    def cancel(self, now: float) -> None:
        """今回の停止を取り消す。延長も解除して0から数え直す。"""
        self._extended_until = None
        self.restart(now)

    def extend(self, now: float, rules: IdleRules) -> None:
        """設定した延長時間が過ぎるまで、次の予告を出さない。"""
        self._extended_until = now + rules.extend_minutes * 60
        self._notice_since = None
        self._overdue_reported = False

    @property
    def in_notice(self) -> bool:
        return self._notice_since is not None

    # --- 判定 ---------------------------------------------------------

    def _deadline(self, rules: IdleRules) -> float:
        deadline = self._counting_from + rules.idle_minutes * 60
        if self._extended_until is not None:
            deadline = max(deadline, self._extended_until)
        return deadline

    def evaluate(
        self, now: float, rules: IdleRules, holds: tuple[Hold, ...], running: bool
    ) -> IdleEvent | None:
        """現在の条件で起きたことを1つ返す。呼ぶたびに内部の段階が進む。"""
        if not rules.enabled or not running:
            self._was_held = False
            self.cancel(now)
            return None

        if holds:
            self._was_held = True
            if self._notice_since is not None:
                self._notice_since = None
                return IdleEvent.NOTICE_WITHDRAWN
            if now + _EPS >= self._deadline(rules) and not self._overdue_reported:
                self._overdue_reported = True
                return IdleEvent.OVERDUE_HELD
            return None

        if self._was_held:
            self._was_held = False
            self.restart(now)
            return None

        if self._notice_since is None:
            if now + _EPS >= self._deadline(rules):
                # 期限の時刻ではなく今から数える。PCの復帰直後でも予告時間を必ず確保する
                self._notice_since = now
                return IdleEvent.NOTICE
            return None

        if now + _EPS >= self._notice_since + rules.notice_minutes * 60:
            return IdleEvent.STOP
        return None

    def next_in(
        self, now: float, rules: IdleRules, holds: tuple[Hold, ...], running: bool
    ) -> float | None:
        """次に判定が変わるまでの秒数。予定がなければ None。"""
        if not rules.enabled or not running:
            return None
        if self._notice_since is not None:
            return max(0.0, self._notice_since + rules.notice_minutes * 60 - now)
        if holds and self._overdue_reported:
            return None
        return max(0.0, self._deadline(rules) - now)

    def status(
        self, now: float, rules: IdleRules, holds: tuple[Hold, ...], running: bool
    ) -> IdleStatus:
        idle_seconds = max(0.0, now - self._counting_from)
        if not rules.enabled:
            return IdleStatus(IdlePhase.DISABLED, idle_seconds, None, None, False, False, holds)
        if not running:
            return IdleStatus(IdlePhase.INACTIVE, idle_seconds, None, None, False, False, ())
        deadline = self._deadline(rules)
        extended = self._extended_until is not None and self._extended_until > now
        if holds:
            return IdleStatus(
                IdlePhase.HELD, idle_seconds, None, None, now + _EPS >= deadline, extended, holds
            )
        if self._notice_since is not None:
            to_stop = max(0.0, self._notice_since + rules.notice_minutes * 60 - now)
            return IdleStatus(IdlePhase.NOTICE, idle_seconds, 0.0, to_stop, True, extended, ())
        to_notice = max(0.0, deadline - now)
        return IdleStatus(
            IdlePhase.COUNTING,
            idle_seconds,
            to_notice,
            to_notice + rules.notice_minutes * 60,
            False,
            extended,
            (),
        )
