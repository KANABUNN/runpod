"""新しい版を永続領域に加えられないときの説明。書き方の決まりは、problems.py と同じ。

次の操作に書く `{check}` と `{add}` は、そのまま実行できるコマンドに置き換わる。書き始めた後で止まったときの
続きの案内（LOOK_AGAIN と NEXT_NUMBER）と、前の版で使うためのコマンドは、どこまで進んだかで変わるため、
表示する側（release.py）で加える。
"""

from collections.abc import Iterable
from pathlib import Path

from .problems import Problem, is_disk_full, original, size

# 工程の名前
KIT = "加える版の点検"
PLACE = "加える先の点検"
WRITE = "永続領域への書き込み"
READ = "読み直しての照合"

LOOK_AGAIN = "新しい版がそろっているかは、数分待ってから {check} を実行すると分かります。"
NEXT_NUMBER = (
    "そろっていない版は、使わず、消さずに残してください。"
    "加え直すときは、手元のPCで、番号を1つ進めた版を準備します。"
)
# 書き始めた後の、想定していない失敗。同じ名前ではやり直せないので、もう一度の実行は勧めない
KEEP_RECORD = "原文と、実行した操作を控えてください。原因を調べる手掛かりになります。"
_CONNECTION = "永続領域がつながっていて、読み書きできるかを確かめてください。"


# --- 送った一式 -----------------------------------------------------------


def kit_not_found(path: Path, detail: str) -> Problem:
    return Problem(
        "KIT_NOT_FOUND",
        KIT,
        f"{path} は、加える版のフォルダーではありません（{detail}）。",
        (
            "PCから送って展開した一式の、版のフォルダーにある restore.sh から実行してください。"
            "永続領域にある入口からは、加えられません。",
            "展開した一式が途中で切れているときは、PCから送り直してください。",
        ),
    )


def kit_broken(release: str, details: Iterable[str]) -> Problem:
    return Problem(
        "KIT_BROKEN",
        KIT,
        f"送った版 {release} が、照合表（checksums.txt）や一覧表と一致しません。",
        ("手元のPCで一式を照合してから、送り直してください。",),
        raw="\n".join(details),
    )


def kit_on_volume(path: Path) -> Problem:
    return Problem(
        "KIT_ON_VOLUME",
        KIT,
        f"加える版のフォルダー {path} が、永続領域の中にあります。",
        ("一時ディスクに展開した一式の、版のフォルダーにある restore.sh から実行してください。",),
    )


# --- 加える先 -------------------------------------------------------------


def release_exists(release: str, state: str, details: Iterable[str] = ()) -> Problem:
    return Problem(
        "RELEASE_EXISTS",
        PLACE,
        f"永続領域に、同じ名前の版 {release} が、すでにあります（{state}）。"
        "上書きも、続きからの書き足しもしません。",
        (LOOK_AGAIN, NEXT_NUMBER),
        raw="\n".join(details),
    )


def release_not_newer(release: str, existing: str) -> Problem:
    return Problem(
        "RELEASE_NOT_NEWER",
        PLACE,
        f"永続領域には、版 {existing} があります。加える版 {release} の番号は、それより大きくなければなりません。",
        ("手元のPCの写しを、いま永続領域にある版と同じにしてから、一式を準備し直してください。",),
    )


def existing_unreadable(details: Iterable[str]) -> Problem:
    return Problem(
        "EXISTING_UNREADABLE",
        PLACE,
        "前からあるファイルの中に、読み取れないものがあります。",
        (
            _CONNECTION,
            "前からあるファイルが変わらないことを確かめられないうちは、新しい版を加えません。"
            "少し待ってから、もう一度実行してください。",
        ),
        raw="\n".join(details),
    )


def not_enough_space(path: Path, needed: int, free: int) -> Problem:
    return Problem(
        "RELEASE_SPACE",
        PLACE,
        f"永続領域の空きが足りません。これから書くのは {size(needed)}、空きは {size(free)} です（{path}）。",
        (
            "Runpodの画面で、永続領域の容量と、使っている量を確かめてください。",
            "空きが十分にあると確かめられたときだけ、{add} --skip-space-check で、この点検を省けます。",
        ),
    )


# --- 書き込みと照合 ---------------------------------------------------------


def folder_not_made(path: Path, error: OSError) -> Problem:
    return Problem(
        "RELEASE_FOLDER_NOT_MADE",
        WRITE,
        f"{path} を作れません。",
        (_CONNECTION, "確かめたら、もう一度 {add} を実行してください。"),
        raw=original(error),
    )


def not_written(path: Path, error: OSError) -> Problem:
    full = f"永続領域の空きがなくなり、{path} を書き終えられません。"
    return Problem(
        "RELEASE_NOT_WRITTEN",
        WRITE,
        full if is_disk_full(error) else f"{path} に書き込めません。",
        (_CONNECTION,),
        raw=original(error),
    )


def kit_changed(name: str) -> Problem:
    return Problem(
        "KIT_CHANGED",
        WRITE,
        f"書いている間に、送った版の {name} の中身が変わりました。",
        ("一時ディスクの空きと、ほかの処理が同じ一式を書き換えていないかを確かめてください。",),
    )


def not_confirmed(release: str, seconds: int, details: Iterable[str]) -> Problem:
    return Problem(
        "RELEASE_NOT_CONFIRMED",
        READ,
        f"書いた版 {release} を、永続領域から読み直して確かめられません（{seconds}秒待ちました）。"
        "照合表は、置いていません。",
        (_CONNECTION,),
        raw="\n".join(details),
    )


def existing_changed(details: Iterable[str]) -> Problem:
    return Problem(
        "EXISTING_CHANGED",
        READ,
        "前からあるファイルが、書き始める前と違います。",
        (
            "原文にある名前を控えて、ほかのPodや、動いている画面が、同じ永続領域に書いていないかを確かめてください。",
            "理由が分かるまで、新しい版は使わないでください。",
        ),
        raw="\n".join(details),
    )


def table_not_confirmed(release: str, seconds: int, details: Iterable[str]) -> Problem:
    return Problem(
        "TABLE_NOT_CONFIRMED",
        READ,
        f"照合表まで置きましたが、版 {release} を、永続領域から読み直して確かめられません（{seconds}秒待ちました）。",
        ("反映に時間がかかっている可能性があります。確かめられるまでは、新しい版を使わないでください。",),
        raw="\n".join(details),
    )
