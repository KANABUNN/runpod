"""障害の説明。失敗した段階、原因、いまの状態、復帰方法を日本語でまとめる。"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from ..backend.base import ServiceProblem
from .catalog import ai_name
from .redact import redact

CONTINUES = "Podは稼働中のため、利用料金は続きます。"
# 実モデル用の画面では、Podを止める操作を行わない。AIを終了しただけで料金が止まると思わせない
STOP_POD_YOURSELF = (
    "AIを終了してもPodの料金は続きます。利用後はRunpodでPodを停止してください。"
)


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
    if value >= 120 and value % 60 == 0:
        return f"{value / 60:g}分"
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


# --- 実モデルの準備と起動 -----------------------------------------------

_SETUP = "Podのターミナルで、モデルの準備（restore.sh model）を行ってください。"
_CHECK_SETUP = "Podのターミナルで restore.sh model check を実行し、足りないものを確かめてください。"
_KINDS = {"model": "モデルのファイル", "server": "推論サーバーのファイル"}


def _size(value: int) -> str:
    return f"{value:,} バイト"


def _gap(facts: Mapping[str, Any]) -> tuple[str, str]:
    """置いてあるファイルを使えない理由と、次の操作。"""
    what, name = _KINDS[facts["what"]], facts.get("name", "")
    match facts["kind"]:
        case "not_given":
            return "モデルの置き場所が指定されていません。", "起動のしかたを、手順書で確かめてください。"
        case "absent":
            return f"{what}が、まだ準備されていません。", _SETUP
        case "unfinished":
            # 取得している最中か、止まったのかは、ここからは見分けられない
            return (
                f"{what}の準備が、まだ終わっていません。確かめ終えた記録がないため、使いません。",
                f"取得している途中なら、終わるまで待ってください。止まっていれば、{_SETUP}"
                "取得できているものは、確かめてから再利用します。",
            )
        case "different":
            return f"{what}の記録が、決めた版と一致しません。", _CHECK_SETUP
        case "missing":
            return (
                f"確かめ終えた記録はありますが、{name} が見つかりません。",
                f"保存した直後なら、数分待ってからもう一度試してください。{_CHECK_SETUP}",
            )
        case "size":
            return (
                f"{name} の大きさが {_size(facts['found'])}で、決めた {_size(facts['wanted'])}と違います。",
                _CHECK_SETUP,
            )
        case "broken":
            return f"{name} の中身が、決めたハッシュ値と一致しません。", _CHECK_SETUP
        case _:
            return f"{what}の置き場所を読み取れません。", "永続領域がつながっているかを確かめてください。"


def missing_reason(problem: ServiceProblem | None) -> str:
    """未導入の理由。起動ボタンを押せない理由として、そのまま画面に出す。"""
    if problem is None:
        return "モデルが未導入です。導入は後続の段階で行います。"
    cause, remedy = _gap(problem.facts)
    return f"{cause}{remedy}この画面からは、取得しません。"


# 推論サーバーが残した記録から、分かることだけを伝える。決めつけないよう「示す記録」と書く
_HINTS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], str]], ...] = (
    (
        re.compile(r"error while loading shared libraries: ([^\s:]+)"),
        lambda m: f"必要なライブラリ（{m.group(1)}）が見つからないことを示す記録があります。",
    ),
    (
        re.compile(r"version [`'](GLIBC\w*_[\d.]+)' not found"),
        lambda m: f"コンテナーのOSが古く、{m.group(1)} がないことを示す記録があります。",
    ),
    (
        re.compile(r"(?i)driver version is insufficient|unsupported display driver"),
        lambda m: "GPUのドライバーが、この推論サーバーには古いことを示す記録があります。",
    ),
    (
        re.compile(r"(?i)no usable GPU|no CUDA-capable device|failed to initialize CUDA"),
        lambda m: "GPUを使えなかったことを示す記録があります。",
    ),
    (
        re.compile(r"(?i)out of memory|failed to allocate"),
        lambda m: "VRAMかメモリーが足りなくなったことを示す記録があります。",
    ),
    (
        re.compile(r"(?i)couldn't bind|address already in use"),
        lambda m: "ポートを使えなかったことを示す記録があります。",
    ),
    (
        re.compile(r"(?i)(?:failed to load|error loading) model"),
        lambda m: "モデルのファイルを読み込めなかったことを示す記録があります。",
    ),
)


def _hint(raw: str | None) -> str:
    for pattern, text in _HINTS:
        if raw and (found := pattern.search(raw)):
            return text(found)
    if raw:
        return "詳しい理由は、原文で確認してください。"
    return "理由を示す記録は取得できませんでした。"


def _ending(code: int) -> str:
    """プロセスの終わり方。Linuxでは、外から止められたときに負の番号になる。"""
    if code >= 0:
        return f"終了コードは {code} です。"
    memory = "コンテナーのメモリーが足りなくなったときにも起きます。" if code == -9 else ""
    return f"シグナル {-code} で止まりました。{memory}"


_OTHERS_ARE_SAFE = "この画面が起動したものではないため、止めていません。"
_RETRY = "「起動を再試行」を押すと、点検からやり直します。"

# 事実から、（題名、原因、次の操作）を作る
_Text = tuple[str, str, tuple[str, ...]]


def _not_started(f: Mapping[str, Any], raw: str | None) -> dict[str, Callable[[], _Text]]:
    """起動の前、または途中で見つかった問題。"""
    return {
        "FILES": lambda: ("モデルか推論サーバーのファイルを使えません", _gap(f)[0], (_gap(f)[1], _RETRY)),
        "PLATFORM": lambda: (
            "この環境では、推論サーバーを動かせません",
            "用意した推論サーバーは、Linux（x86_64）用です。",
            ("実モデルは、RunpodのPodの中で起動してください。",),
        ),
        "SPACE": lambda: (
            "一時領域の空き容量が足りません",
            f"推論サーバーを展開するのに {f['needed_mib']:,} MiB 必要ですが、空きは {f['free_mib']:,} MiB です。",
            ("一時領域にある不要なファイルを減らしてください。モデルは一時領域にはコピーしません。", _RETRY),
        ),
        "UNPACK": lambda: (
            "推論サーバーを展開できません",
            "永続領域にある配布物を、一時領域へ展開している途中で失敗しました。",
            ("一時領域の空き容量と、永続領域がつながっているかを確かめてください。", _RETRY),
        ),
        "GPU_UNREADABLE": lambda: (
            "GPUを確認できません",
            "nvidia-smi からGPUの状態を読み取れませんでした。GPUが割り当てられていない可能性があります。",
            (
                "Podのターミナルで nvidia-smi を実行し、GPUが表示されるかを確かめてください。",
                "表示されない場合は、Podを停止し、GPUの付いたPodで起動し直してください。",
            ),
        ),
        "GPU_SHORT": lambda: (
            "GPUのVRAMが足りません",
            f"起動には {f['needed_mib']:,} MiB 以上の空きが要る見込みですが、"
            f"空きは {f['free_mib']:,} MiB です（全体は {f['total_mib']:,} MiB）。",
            (
                "ほかにGPUを使っているもの（JupyterLabのノートブックなど）があれば、終了してください。",
                "GPUの種類が想定と違う場合は、Podの構成を確かめてください。",
                _RETRY,
            ),
        ),
        "PORT": lambda: (
            f"ポート {f['port']} を使えません",
            f"ほかの処理が、ポート {f['port']} を使っています。{_OTHERS_ARE_SAFE}",
            ("その処理が不要なら、起動した人が終了させてください。", _RETRY),
        ),
        "CANNOT_RUN": lambda: (
            "推論サーバーを実行できません",
            "推論サーバーの実行を始められませんでした。",
            ("「ログ・復旧」の原文を控えて、手順書の「失敗したとき」を確かめてください。", _RETRY),
        ),
        "EXITED": lambda: (
            "推論サーバーが、起動の途中で終了しました",
            f"{_ending(f['code'])}{_hint(raw)}",
            (
                _RETRY,
                "繰り返し失敗するときは、「ログ・復旧」の原文を控えて、AIを終了した状態にしてください。",
            ),
        ),
        "NOT_OURS": lambda: (
            f"ポート {f['port']} で、別のサーバーが応えています",
            f"一時鍵を確かめない応答がありました。{_OTHERS_ARE_SAFE}",
            ("そのサーバーが不要なら、起動した人が終了させてください。", _RETRY),
        ),
        "KEY_REFUSED": lambda: (
            "推論サーバーが、一時鍵を受け付けません",
            f"ポート {f['port']} の応答を、この画面が起動したものと確かめられません。",
            (_RETRY,),
        ),
        "SERVER_DIFFERENT": lambda: (
            "推論サーバーの版が、決めたものと違います",
            f"名乗っている版は {f['found']} で、決めた版は {f['wanted']} です。",
            (_CHECK_SETUP, _RETRY),
        ),
        "ALIAS": lambda: (
            "読み込まれたモデルを確かめられません",
            f"モデルの呼び名が {f['found']} で、決めた {f['wanted']} と違います。",
            (_CHECK_SETUP, _RETRY),
        ),
        "NO_VISION": lambda: (
            "画像の入力に対応していません",
            "推論サーバーは応答しましたが、画像入力部が読み込まれていません。",
            (_CHECK_SETUP, _RETRY),
        ),
        "CONTEXT": lambda: (
            "文脈枠の大きさが、決めたものと違います",
            f"推論サーバーの文脈枠は {f['found']:,} トークンで、決めた {f['wanted']:,} トークンと違います。",
            (_RETRY,),
        ),
        "GPU_NOT_USED": lambda: (
            "GPUで動いていることを確かめられません",
            f"VRAMの増加は {f['grown_mib']:,} MiB で、モデルの大きさから見込む {f['wanted_mib']:,} MiB に"
            "届きません。CPUだけで動いている可能性があるため、利用可能にはしません。",
            (
                "「ログ・復旧」の原文で、GPUに載った層の数（offloaded）を確かめてください。",
                "ドライバーの版と、nvidia-smi の表示を、手順書で確かめてください。",
                _RETRY,
            ),
        ),
        "VRAM_UNKNOWN": lambda: (
            "GPUで動いていることを確かめられません",
            "読み込みの後に、VRAMの使用量を取得できませんでした。",
            ("Podのターミナルで nvidia-smi を実行し、表示されるかを確かめてください。", _RETRY),
        ),
        "ANSWER": lambda: (
            "推論サーバーの応答を読み取れません",
            f"確認のための問い合わせ（{f['path']}）に、想定した形の応答がありませんでした。",
            (_RETRY,),
        ),
    }


def _stopped_working(f: Mapping[str, Any], raw: str | None) -> dict[str, Callable[[], _Text]]:
    """利用可能になった後に起きた問題。"""
    again = "下のボタンで、残った処理を片付けてから起動し直せます。"
    return {
        "DIED": lambda: (
            "推論サーバーが、途中で終了しました",
            f"{_ending(f['code'])}{_hint(raw)}",
            (again, "繰り返すときは、画像の枚数や返答の長さを減らしてください。"),
        ),
        "SILENT": lambda: (
            "推論サーバーの応答がありません",
            f"処理は動いていますが、{_seconds(f['seconds'])}のあいだ応答がありません。",
            (again,),
        ),
        "INTERRUPT": lambda: (
            "生成が止まったことを確かめられません",
            f"中断を頼みましたが、{_seconds(f['seconds'])}待っても、推論サーバーの処理が終わりません。",
            (f"次の生成は始めていません。{again}",),
        ),
    }


def service_problem(at: datetime, target: str, problem: ServiceProblem) -> Failure:
    """接続先が伝えた事実から、説明を組み立てる。"""
    before = _not_started(problem.facts, problem.raw)
    after = _stopped_working(problem.facts, problem.raw)
    title, cause, remedies = {**before, **after}[problem.code]()
    started = problem.code in after
    return Failure(
        scope="ai",
        code=f"AI_{problem.code}",
        title=title,
        at=at,
        cause=cause,
        effect=("いまは会話できません。" if started else f"「{ai_name(target)}」は利用できません。")
        + CONTINUES,
        remedies=remedies,
        actions=(
            FailureAction("retry", "終了して起動し直す" if started else "起動を再試行", primary=True),
            FailureAction("release", "終了して停止中に戻す" if started else "起動をやめて停止中に戻す"),
        ),
        service=target,
        target=target,
        **_raw(problem.raw),
    )


# --- 処理の失敗 ---------------------------------------------------------

_SEND_AGAIN = "「入力欄に戻す」を押すと、同じ内容を書き直さずに送れます。"

# 処理の失敗の符号と、（原因、次の操作）
_JOB_FAILURES = {
    "REPLY_CUT": ("返答の途中で、推論サーバーとの接続が切れました。", _SEND_AGAIN),
    "REPLY_UNFINISHED": ("書き終えたという知らせがないまま、返答が終わりました。", _SEND_AGAIN),
    "REPLY_SILENT": ("返答の続きが、時間内に届きませんでした。", _SEND_AGAIN),
    "REPLY_REFUSED": (
        "推論サーバーが、この内容を受け付けませんでした。",
        f"{_SEND_AGAIN}画像や文章を減らすと、受け付けられることがあります。",
    ),
    "REPLY_ERROR": ("返答の途中で、推論サーバーが失敗を知らせました。", _SEND_AGAIN),
    "REPLY_UNREADABLE": ("推論サーバーの応答を読み取れませんでした。", _SEND_AGAIN),
    "REPLY_EMPTY": ("返答が空のまま終わりました。", _SEND_AGAIN),
    "REPLY_STUCK": (
        "生成を止めるよう頼みましたが、止まったことを確かめられませんでした。",
        f"AIを起動し直してから、{_SEND_AGAIN}",
    ),
    "SERVER_GONE": (
        "推論サーバーが終了したため、返答を受け取れませんでした。",
        f"AIを起動し直してから、{_SEND_AGAIN}",
    ),
    "CONTEXT_FULL": (
        "順番が来た時点で、文脈枠に収まりませんでした。",
        f"{_SEND_AGAIN}返答の長さの上限を下げるか、新しい会話を始めてください。",
    ),
}


def job_failure(code: str | None) -> tuple[str, str]:
    """処理が失敗した原因と、次の操作。原因が分からないときは、空の文字列にする。"""
    return _JOB_FAILURES.get(
        code or "",
        (
            "",
            "入力内容は画面に残っています。もう一度実行してください。"
            "繰り返すときは、画像の大きさや文章の長さを小さくしてください。",
        ),
    )
