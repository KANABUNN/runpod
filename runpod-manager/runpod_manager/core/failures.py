"""障害の説明。失敗した段階、原因、いまの状態、復帰方法を日本語でまとめる。"""

from dataclasses import dataclass, replace
from datetime import datetime

from .catalog import ai_name
from .redact import redact

CONTINUES = "Podは稼働中のため、利用料金は続きます。"


@dataclass(frozen=True)
class FailureAction:
    id: str
    label: str
    primary: bool = False


@dataclass(frozen=True)
class Failure:
    # "ai"（AIの起動・終了）、"monitor"（監視）、"pod"（Podの停止）
    scope: str
    code: str
    title: str
    at: datetime
    cause: str
    effect: str
    remedies: tuple[str, ...]
    actions: tuple[FailureAction, ...]
    raw: str | None = None
    raw_masked: int = 0
    stage_label: str | None = None
    stage_number: int | None = None
    stage_total: int | None = None
    # エラーになったAIと、起動するはずだったAI
    service: str | None = None
    target: str | None = None

    def at_stage(self, label: str, number: int, total: int) -> "Failure":
        return replace(self, stage_label=label, stage_number=number, stage_total=total)


def _raw(text: str | None) -> dict[str, object]:
    if not text:
        return {}
    cleaned = redact(text)
    return {"raw": cleaned.text, "raw_masked": cleaned.count}


def _seconds(value: float) -> str:
    return f"{value:g}秒"


def _cleanup_actions(target: str | None) -> tuple[FailureAction, ...]:
    if target is None:
        return (FailureAction("release", "解放を再試行", primary=True),)
    return (
        FailureAction("retry", f"再試行して「{ai_name(target)}」を起動", primary=True),
        FailureAction("release", "起動はやめて、片付けだけ再試行"),
    )


def vram_not_released(
    at: datetime,
    source: str | None,
    target: str | None,
    used_mib: int | None,
    waited: float,
    raw: str,
) -> Failure:
    """`used_mib` が None なら、使用量そのものを取得できていない。"""
    if used_mib is None:
        ended = f"「{ai_name(source)}」を終了しましたが、" if source is not None else ""
        cause = (
            f"{ended}{_seconds(waited)}待ってもVRAMの使用量を取得できず、"
            "空いたことを確かめられません。"
        )
    elif source is not None:
        cause = (
            f"「{ai_name(source)}」を終了しましたが、{_seconds(waited)}待っても"
            f"VRAMが {used_mib:,} MiB 使われたままです。"
            "終了しきれなかった処理が残っている可能性があります。"
        )
    else:
        cause = (
            f"AIを起動していない状態で、VRAMが {used_mib:,} MiB 使われています。"
            "ほかの処理が残っている可能性があります。"
        )
    effect = f"「{ai_name(target)}」は起動していません。" if target else ""
    return Failure(
        scope="ai",
        code="VRAM_RELEASE_TIMEOUT",
        title="VRAMの解放を確認できないため、次の処理を止めました",
        at=at,
        cause=cause,
        effect=effect + CONTINUES,
        remedies=(
            "下のボタンで、残った処理の片付けとVRAMの確認をやり直してください。",
            "繰り返し失敗するときは、成果物を手元に保存してからPodを停止し、"
            "Runpodコンソールから起動し直してください。",
        ),
        actions=_cleanup_actions(target),
        service=source or target,
        target=target,
        **_raw(raw),
    )


def shutdown_timeout(
    at: datetime, source: str, target: str | None, waited: float, raw: str
) -> Failure:
    effect = f"「{ai_name(target)}」は起動していません。" if target else ""
    return Failure(
        scope="ai",
        code="AI_STOP_TIMEOUT",
        title=f"「{ai_name(source)}」の終了を確認できません",
        at=at,
        cause=f"終了を要求しましたが、{_seconds(waited)}待っても動作が続いています。",
        effect=effect + CONTINUES,
        remedies=("下のボタンで、終了とVRAMの確認をやり直してください。",),
        actions=_cleanup_actions(target),
        service=source,
        target=target,
        **_raw(raw),
    )


def start_crashed(at: datetime, target: str, raw: str) -> Failure:
    # 原因は決めつけず、原文から分かることだけを書く
    if "out of memory" in raw.lower():
        reason = "原文にはメモリー不足を示す記録があります。"
    elif raw:
        reason = "詳しい理由は、原文で確認してください。"
    else:
        reason = "理由を示す記録は取得できませんでした。"
    return Failure(
        scope="ai",
        code="AI_START_CRASHED",
        title=f"「{ai_name(target)}」を起動できませんでした",
        at=at,
        cause="起動の途中で処理が終了しました。" + reason,
        effect="いま使えるAIはありません。" + CONTINUES,
        remedies=(
            "「起動を再試行」を押すと、VRAMが空いていることを確かめてから起動し直します。",
            "繰り返し失敗するときは、「ログ・復旧」の原文を控えてから別のAIを選ぶか、"
            "Podを停止してください。",
        ),
        actions=(
            FailureAction("retry", "起動を再試行", primary=True),
            FailureAction("release", "起動をやめて停止中に戻す"),
        ),
        service=target,
        target=target,
        **_raw(raw),
    )


def start_timeout(
    at: datetime, target: str, waited: float, raw: str, *, running: bool
) -> Failure:
    if running:
        cause = (
            f"起動の処理は動いていますが、{_seconds(waited)}待っても応答がありません。"
            "モデルの読み込みが途中で止まっている可能性があります。"
        )
    else:
        cause = (
            f"起動を要求しましたが、{_seconds(waited)}待っても処理が始まりません。"
            "要求が届いていない可能性があります。"
        )
    return Failure(
        scope="ai",
        code="AI_START_TIMEOUT",
        title=f"「{ai_name(target)}」の応答を確認できません",
        at=at,
        cause=cause,
        effect="まだ利用できません。" + CONTINUES,
        remedies=(
            "「起動を再試行」を押すと、いったん終了してVRAMの解放を確かめてから起動し直します。",
            "繰り返し失敗するときは、Podを停止し、Runpodコンソールから起動し直してください。",
        ),
        actions=(
            FailureAction("retry", "起動を再試行", primary=True),
            FailureAction("release", "起動をやめて停止中に戻す"),
        ),
        service=target,
        target=target,
        **_raw(raw),
    )


def monitor_lost(at: datetime, raw: str) -> Failure:
    return Failure(
        scope="monitor",
        code="MONITOR_LOST",
        title="Podの状態を確認できません",
        at=at,
        cause="監視の接続が切れ、Podから状態を取得できなくなりました。",
        effect=(
            "Podの停止や課金の終了を意味するものではありません。"
            "稼働と課金が続いているものとして扱います。"
        ),
        remedies=(
            "「再接続」を押して、状態を取り直してください。",
            "再接続できないときは、RunpodコンソールでPodの状態を確認してください。",
        ),
        actions=(FailureAction("reconnect", "再接続", primary=True),),
        **_raw(raw),
    )


def pod_stop_unconfirmed(at: datetime, waited: float, raw: str) -> Failure:
    return Failure(
        scope="pod",
        code="POD_STOP_UNCONFIRMED",
        title="Podが停止したことを確認できません",
        at=at,
        cause=f"停止を要求しましたが、{_seconds(waited)}待っても停止済みになりません。",
        effect="Podの稼働と課金が続いている可能性があります。",
        remedies=(
            "「状態を再確認」を押して、いまの状態を取り直してください。",
            "確認できないときは、すぐにRunpodコンソールを開き、"
            "稼働中であれば手動で停止してください。",
        ),
        actions=(FailureAction("recheck", "状態を再確認", primary=True),),
        **_raw(raw),
    )
