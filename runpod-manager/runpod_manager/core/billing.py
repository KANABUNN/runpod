"""今回の推定稼働料金。計算は丸めず、丸めは表示用の文字列を作るときだけ行う。"""

from decimal import ROUND_HALF_UP, Decimal

SECONDS_PER_HOUR = Decimal(3600)
DEFAULT_RATE = Decimal("0.60")


def accrued_cost(running_seconds: float, rate_per_hour: Decimal) -> Decimal:
    """稼働秒数 × 時間単価 ÷ 3,600（米ドル、丸めなし）。"""
    return Decimal(str(max(0.0, running_seconds))) * rate_per_hour / SECONDS_PER_HOUR


def format_usd(amount: Decimal) -> str:
    """画面表示用。小数第2位へ四捨五入する。"""
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
