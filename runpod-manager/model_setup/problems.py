"""モデルの準備を続けられないときの説明。書き方の決まりは、restore/problems.py と同じ。

次の操作に書く次の5つは、そのまま実行できるコマンドに置き換わる（cli.py の `_commands`）。

    {check}   点検する            {fetch}   取得を始める、または続ける
    {verify}  置いたものを照合する  {repair}  置いたものを読み直し、固定表と違うものを取得し直す
    {confirm} 先へ進む前に、最初に指定された範囲を、全部照合する

どれにも、最初に指定された対象（--only）が付く。案内どおりに進めて、取得する範囲が広がることはない。
照合が合わなかったときは、{confirm} のほかを、合わなかった対象だけに絞る。
`{me} fetch` のように書くと対象が抜けるので、ここでは `{me}` を使わない。
"""

from collections.abc import Iterable
from pathlib import Path

from restore.problems import Problem, original

# 工程の名前
STATE = "準備の状態の点検"
SPACE = "保存先の空きの点検"
ASK = "配布元との照合"
GET = "取得"
WRITE = "永続領域への書き込み"
READ = "読み直しての照合"

_AGAIN = "もう一度 {fetch} を実行してください。受け取ったところまでは、確かめてから使います。"
_REPAIR = "{repair} を実行してください。置いてあるものを読み直し、固定表と違うものと、足りないものを取得します。"
_CHECK_VOLUME = "永続領域がつながっていて、書き込めるかを確かめてください。"


def amount(count: int) -> str:
    """容量。配布元の表示（GB）と、管理画面の表示（GiB）の両方で書く。"""
    return f"{count / 1e9:,.2f} GB（{count / 2**30:,.2f} GiB）"


# --- 点検 ----------------------------------------------------------------


def no_models_folder(path: Path) -> Problem:
    return Problem(
        "MODELS_UNREADABLE",
        STATE,
        f"モデルの置き場所 {path} を読み取れません。",
        (_CHECK_VOLUME,),
    )


def record_disagrees(label: str, folder: Path, detail: str) -> Problem:
    return Problem(
        "RECORD_DISAGREES",
        STATE,
        f"{label}には、照合を終えた記録がありますが、いまのファイルと合いません（{detail}）。",
        (
            "置いた直後なら、反映に時間がかかっている可能性があります。数分待ってから、もう一度実行してください。",
            f"変わらない場合は、{_REPAIR}",
        ),
        raw=str(folder),
    )


def not_enough_space(path: Path, needed: int, free: int) -> Problem:
    return Problem(
        "VOLUME_SPACE",
        SPACE,
        f"永続領域の空きが足りません。これから書くのは {amount(needed)}、空きは {amount(free)} です（{path}）。",
        (
            "永続領域の不要なファイルを減らすか、容量を確かめてください。",
            "空きが十分にあると、Runpodの画面で確かめられたときは、"
            "{fetch} --skip-space-check で、この点検を省けます。",
        ),
    )


# --- 配布元 ---------------------------------------------------------------


def cannot_reach(host: str, raw: str) -> Problem:
    return Problem(
        "CANNOT_REACH",
        ASK,
        f"配布元（{host}）に接続できません。",
        (
            "Podから外部に接続できるかを確かめて、もう一度実行してください。",
            "接続せずに、置いてあるものだけを点検するときは、{check} --offline を実行してください。",
        ),
        raw=raw,
    )


def certificate(host: str, raw: str) -> Problem:
    return Problem(
        "CERTIFICATE",
        ASK,
        f"配布元（{host}）が本物かを、証明書で確かめられません。",
        ("コンテナーに、証明書の一覧（Ubuntuでは ca-certificates）が入っているかを確かめてください。",),
        raw=raw,
    )


def refused(host: str, status: int) -> Problem:
    hints = {
        401: "利用の登録が必要になった可能性があります。この処理は、鍵やトークンを使いません。",
        403: "短い時間に尋ねた回数が多すぎるか、利用の登録が必要になった可能性があります。",
        404: "決めた版が、配布元からなくなった可能性があります。",
        429: "短い時間に尋ねた回数が多すぎます。",
    }
    return Problem(
        "REFUSED",
        ASK,
        f"配布元（{host}）が、応答を断りました（{status}）。{hints.get(status, '')}",
        (
            "1時間ほど待ってから、もう一度実行してください。",
            "変わらない場合は、固定表の見直しが必要です。別の版や、ほかの量子化版へは、自動で切り替えません。",
        ),
    )


def unreadable_answer(host: str, raw: str) -> Problem:
    return Problem(
        "ANSWER_UNREADABLE",
        ASK,
        f"配布元（{host}）の応答を読み取れません。",
        ("時間をおいて、もう一度実行してください。変わらない場合は、原文を控えてください。",),
        raw=raw,
    )


# 配布元と固定表が違うときは、やり直しを勧めない。取得を止めて調べる
_STOP = (
    "取得を止めて、原文を控えてください。配布元で差し替えられたか、固定表が誤っています。",
    "別の版や、ほかの量子化版へは、自動で切り替えません。使う版を決め直すには、固定表の変更が必要です。",
)


def source_differs(host: str, details: Iterable[str]) -> Problem:
    return Problem(
        "SOURCE_DIFFERS",
        ASK,
        f"配布元（{host}）の情報が、固定表と一致しません。何も取得していません。",
        _STOP,
        raw="\n".join(details),
    )


def offer_differs(host: str, name: str, detail: str) -> Problem:
    """情報は固定表と同じだったのに、実際に送られてくるものが違う。"""
    return Problem(
        "OFFER_DIFFERS",
        GET,
        f"配布元（{host}）が送ってくる {name} が、固定表と一致しません。受け取らずに止めました。",
        _STOP,
        raw=detail,
    )


# --- 取得と照合 -----------------------------------------------------------


def not_received(name: str, raw: str) -> Problem:
    return Problem(
        "NOT_RECEIVED",
        GET,
        f"{name} を、最後まで受け取れませんでした。つなぎ直しても、先へ進みません。",
        ("Podから外部に接続できるかを確かめてください。", _AGAIN),
        raw=raw,
    )


def received_differs(name: str, detail: str) -> Problem:
    return Problem(
        "RECEIVED_DIFFERS",
        GET,
        f"受け取った {name} が、固定表と一致しません（{detail}）。",
        (
            "もう一度だけ {fetch} を実行してください。このファイルは、最初から取得し直します。",
            "それでも一致しない場合は、取得を止めて、この表示を控えてください。配布元で差し替えられた可能性があります。",
        ),
    )


def not_settled(name: str, detail: str) -> Problem:
    """受け取った直後の読み直しで違った。まだ記録を置いていないので、`fetch` で続けられる。"""
    return Problem(
        "NOT_SETTLED",
        READ,
        f"永続領域から読み直した {name} が、固定表と一致しません（{detail}）。",
        (
            "反映に時間がかかっている可能性があります。数分待ってから、{fetch} を実行してください。"
            "置いてあるものを先に読み直し、まだ違うときだけ、受け取り直します。",
            "繰り返す場合は、取得を止めて、永続領域がつながっているかと、空き容量を確かめてください。",
        ),
    )


def read_differs(name: str, detail: str) -> Problem:
    """照合を終えた記録があるのに、読み直すと違った。

    照合は読み取りだけで、記録を書き換えない。管理画面からは使えるものに見えたままなので、起動を控えてもらう。
    """
    return Problem(
        "READ_DIFFERS",
        READ,
        f"永続領域から読み直した {name} が、固定表と一致しません（{detail}）。",
        (
            "会話AIの起動を控えてください。管理画面の「起動」は、記録と大きさが合っていれば押せますが、押さないでください。",
            "反映が遅れている可能性があります。2分待ってから、{verify} を実行してください。",
            f"まだ一致しない場合は、{_REPAIR}",
            "起動する前に、{confirm} を実行し、「すべて、固定表と一致しました。」と出ることを確かめてください。",
        ),
    )


def not_written(path: Path, error: OSError) -> Problem:
    return Problem(
        "MODEL_NOT_WRITTEN",
        WRITE,
        f"{path} に書き込めません。",
        (_CHECK_VOLUME, _AGAIN),
        raw=original(error),
    )


def volume_full(path: Path, error: OSError) -> Problem:
    return Problem(
        "VOLUME_FULL",
        WRITE,
        f"書き込みの途中で、永続領域の空きがなくなりました（{path}）。",
        ("永続領域の不要なファイルを減らすか、容量を確かめてください。", _AGAIN),
        raw=original(error),
    )


def cannot_read(path: Path, error: OSError) -> Problem:
    return Problem(
        "MODEL_UNREADABLE",
        READ,
        f"{path} を読み取れません。",
        ("永続領域がつながっているかを確かめて、もう一度実行してください。",),
        raw=original(error),
    )


def nothing_to_verify(label: str) -> Problem:
    return Problem(
        "NOTHING_TO_VERIFY",
        STATE,
        f"{label}は、まだ準備が終わっていません。照合するものがありません。",
        ("先に {fetch} を実行してください。",),
    )


def busy(path: Path) -> Problem:
    return Problem(
        "MODEL_BUSY",
        STATE,
        "別のモデルの準備が、このPodで動いています。同時には実行できません。",
        ("動いている処理が終わるのを待ってから、もう一度実行してください。",),
        raw=str(path),
    )
