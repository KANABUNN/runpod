"""復元を続けられないときの説明。

どの工程で、何が原因で止まり、次に何をすればよいかを、必ず1組にして日本語で残す。
影響を受けた範囲は、そのときの状態で変わるため、表示する側（cli.py）で加える。
"""

import errno
import traceback
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

# 工程の名前。画面の表示と記録の両方で使う
SOURCE = "復元元の点検"
RELEASE = "版の選択"
AREA = "一時領域の点検"
SPACE = "容量の点検"
PORT = "ポートの点検"
COPY = "配布物の取り込み"
UNPACK = "展開"
INSTALL = "JupyterLabと日本語パックの導入"
JAPANESE = "日本語表示の確認"
SEAL = "完成の記録"
START = "起動"
STOP = "終了"
SETTINGS = "設定の控え"


@dataclass(eq=False)
class Problem(Exception):
    """利用者に説明できる失敗。

    次の操作に書く `{me}` は、利用者が使っているコマンドに置き換わる。
    `{prepare}` は、復元用の一式を準備する方法に置き換わる。
    """

    code: str
    stage: str
    cause: str
    next: tuple[str, ...]
    # OSやほかのプログラムが出した文。書き換えずに残す
    raw: str = ""
    # 決まった文では足りないときだけ、影響を受けた範囲をここに書く
    effect: str = ""

    def __str__(self) -> str:
        return f"{self.code}：{self.cause}"


def original(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def is_disk_full(error: OSError) -> bool:
    # Windowsの112は容量不足、39はディスクがいっぱいで書き終えられない
    full = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
    return error.errno in full or getattr(error, "winerror", None) in (112, 39)


def size(count: float) -> str:
    return f"{count / 1024 / 1024:,.0f} MiB"


# --- 復元元（永続領域） --------------------------------------------------


def source_missing(path: Path) -> Problem:
    return Problem(
        "SOURCE_MISSING",
        SOURCE,
        f"復元元のフォルダー {path} が見つかりません。"
        "ボリュームがマウントされていないか、場所の指定が違います。",
        (
            "ボリュームのマウント先と、指定した場所（--persistent）が同じかを確かめてください。",
            "同じ名前の空のフォルダーを作って進めないでください。本物の保存先と区別できなくなります。",
            "まだ準備していない場合は、{prepare}",
        ),
    )


def source_not_folder(path: Path) -> Problem:
    return Problem(
        "SOURCE_NOT_FOLDER",
        SOURCE,
        f"復元元に指定した {path} は、フォルダーではなくファイルです。",
        ("ボリュームのマウント先と、指定した場所（--persistent）が同じかを確かめてください。",),
    )


def source_empty(path: Path) -> Problem:
    return Problem(
        "SOURCE_EMPTY",
        SOURCE,
        f"復元元の {path} は、空のフォルダーです。"
        "ボリュームがマウントされていないか、復元用の一式をまだ入れていません。",
        (
            "ボリュームが接続されているかを確かめてください。"
            "接続されていないときは、ここにファイルを作っても、ボリュームには保存されません。",
            "接続されている新しいボリュームなら、{prepare}",
        ),
    )


def source_not_given() -> Problem:
    return Problem(
        "SOURCE_NOT_GIVEN",
        SOURCE,
        "前回の起動の記録がないため、復元元の場所が分かりません。",
        ("--persistent に、ボリュームのマウント先を指定して、もう一度実行してください。",),
    )


def source_not_mounted(path: Path) -> Problem:
    return Problem(
        "SOURCE_NOT_MOUNTED",
        SOURCE,
        f"{path} には、ボリュームがマウントされていません。Podを停止すると消える、普通のフォルダーです。",
        (
            "ボリュームの実際のマウント先を確かめ、その場所を --persistent に指定してください。",
            "手元のPCでの予行演習なら、--rehearsal を付けてください。",
        ),
    )


def source_unreadable(path: Path, error: OSError) -> Problem:
    return Problem(
        "SOURCE_UNREADABLE",
        SOURCE,
        f"{path} はありますが、読み取れません。",
        (
            "このフォルダーやファイルを読む権限があるかを確かめてください。",
            "ボリュームとの接続が切れた可能性もあります。少し待ってから、もう一度実行してください。",
        ),
        raw=original(error),
    )


def not_a_setup(path: Path) -> Problem:
    return Problem(
        "NOT_A_SETUP_AREA",
        SOURCE,
        f"{path} は空ではありませんが、復元用の目印（setup/volume.json）がありません。"
        "別のボリュームを指しているか、復元用の一式をまだ準備していません。",
        (
            "指定した場所（--persistent）が、復元用の一式を入れたボリュームかを確かめてください。",
            "まだ準備していない場合は、{prepare}",
        ),
    )


def volume_id_broken(path: Path, raw: str = "") -> Problem:
    return Problem(
        "VOLUME_ID_BROKEN",
        SOURCE,
        f"復元用の目印（{path}）の内容が壊れていて、保存先の識別番号を読み取れません。",
        (
            "正しいボリュームだと確かめられる場合は、手元の控えにある volume.json を入れ直してください。",
            "控えがない場合は、別の新しい保存先に、復元用の一式を準備してください。",
        ),
        raw=raw,
    )


def volume_id_mismatch(path: Path, expected: str, actual: str) -> Problem:
    return Problem(
        "VOLUME_ID_MISMATCH",
        SOURCE,
        f"{path} の識別番号が、指定と違います。指定した番号は {expected}、"
        f"接続されている保存先の番号は {actual} です。別のボリュームが接続されています。",
        (
            "復元に使うボリュームが接続されているかを確かめてください。",
            "接続先が正しければ、指定する識別番号（--volume-id）を直してください。",
        ),
    )


# --- 版と一覧表 ---------------------------------------------------------


def no_release(path: Path, unfinished: Iterable[str]) -> Problem:
    names = "、".join(unfinished)
    left = f"準備が途中で止まっている版（{names}）はありますが、使いません。" if names else ""
    return Problem(
        "NO_RELEASE",
        RELEASE,
        f"{path} に、準備が完了した版がありません。{left}",
        ("{prepare}",),
    )


def release_not_found(name: str, available: Iterable[str]) -> Problem:
    names = "、".join(available) or "ありません"
    return Problem(
        "RELEASE_NOT_FOUND",
        RELEASE,
        f"指定した版 {name} は、復元元にありません。準備が完了している版：{names}",
        ("版の名前を確かめて、もう一度実行してください。指定しなければ、いちばん新しい版を使います。",),
    )


def release_unfinished(name: str) -> Problem:
    return Problem(
        "RELEASE_UNFINISHED",
        RELEASE,
        f"指定した版 {name} は、準備が途中で止まっています。",
        ("ほかの版を指定するか、{prepare}",),
    )


def list_broken(release: str, detail: str, raw: str = "") -> Problem:
    return Problem(
        "LIST_BROKEN",
        RELEASE,
        f"版 {release} の一覧表が壊れています（{detail}）。",
        (
            "ボリュームへ入れた直後なら、反映に時間がかかっている可能性があります。"
            "数分待ってから、もう一度実行してください。",
            "変わらない場合は、{prepare}",
        ),
        raw=raw,
    )


def format_unknown(release: str, found: object, known: int) -> Problem:
    return Problem(
        "FORMAT_UNKNOWN",
        RELEASE,
        f"版 {release} の一覧表は形式 {found} で、この復元処理が読める形式 {known} と違います。",
        ("一式と同じ版の復元処理（その版のフォルダーにある restore.pyz）を使ってください。",),
    )


def wrong_target(release: str, here: str, available: Iterable[str]) -> Problem:
    return Problem(
        "WRONG_TARGET",
        RELEASE,
        f"版 {release} には、この環境（{here}）で動くものが入っていません。"
        f"入っているもの：{'、'.join(available)}",
        ("この環境用のものを含めて、{prepare}",),
    )


def part_missing(release: str, file: str) -> Problem:
    return Problem(
        "PART_MISSING",
        RELEASE,
        f"版 {release} の配布物 {file} がありません。",
        (
            "ボリュームへ入れている途中なら、終わるのを待ってから、もう一度実行してください。",
            "変わらない場合は、{prepare}",
        ),
    )


def part_broken(release: str, file: str, detail: str) -> Problem:
    return Problem(
        "PART_BROKEN",
        COPY,
        f"版 {release} の配布物 {file} が、一覧表と一致しません（{detail}）。壊れているか、途中で切れています。",
        (
            "ボリュームへ入れた直後なら、反映に時間がかかっている可能性があります。"
            "数分待ってから、もう一度実行してください。",
            "変わらない場合は、{prepare}",
        ),
    )


def mode_not_available(release: str, mode: str) -> Problem:
    return Problem(
        "MODE_NOT_AVAILABLE",
        RELEASE,
        f"版 {release} の管理画面には、指定した種類（{mode}）がありません。",
        (
            "実モデル用の画面を使うには、0.4.0以降の版を指定してください。{me} status で、復元済みの版を確かめられます。",
            "デモでよければ、--mode を付けずに、もう一度実行してください。",
        ),
    )


# --- 一時領域と容量 -------------------------------------------------------


def area_parent_missing(path: Path) -> Problem:
    return Problem(
        "AREA_PARENT_MISSING",
        AREA,
        f"一時領域 {path} を作れません。1つ上のフォルダー {path.parent} がありません。",
        ("一時領域の場所（--temporary）の指定に、書き間違いがないかを確かめてください。",),
    )


def area_overlaps(area: Path, source: Path) -> Problem:
    return Problem(
        "AREA_OVERLAPS",
        AREA,
        f"一時領域 {area} と復元元 {source} が重なっています。復元元のファイルを変えてしまうおそれがあります。",
        ("一時領域（--temporary）には、復元元の外にある、別のフォルダーを指定してください。",),
    )


def area_not_ours(path: Path, detail: str) -> Problem:
    return Problem(
        "AREA_NOT_OURS",
        AREA,
        f"一時領域 {path} は、この復元処理が使っているフォルダーではありません（{detail}）。",
        (
            "空のフォルダーか、まだない場所を --temporary に指定してください。",
            "このフォルダーにあるファイルは変えていません。",
        ),
    )


def area_not_writable(path: Path, error: OSError, stage: str = AREA) -> Problem:
    return Problem(
        "AREA_NOT_WRITABLE",
        stage,
        f"一時領域 {path} に書き込めません。",
        (
            "書き込みの権限がある場所を --temporary に指定してください。",
            "ウイルス対策ソフトなどがファイルを使っていることもあります。少し待ってから、もう一度実行してください。",
        ),
        raw=original(error),
    )


def path_too_long(path: Path, length: int, limit: int) -> Problem:
    return Problem(
        "PATH_TOO_LONG",
        AREA,
        f"一時領域 {path} の場所が深すぎます。いちばん長いファイルのパスが約 {length} 文字になり、"
        f"このWindowsの上限 {limit} 文字を超えます。",
        (r"C:\runpod-test のような、短い場所を --temporary に指定してください。",),
    )


def not_enough_space(path: Path, needed: int, free: int) -> Problem:
    return Problem(
        "NOT_ENOUGH_SPACE",
        SPACE,
        f"一時領域の空きが足りません。必要なのは約 {size(needed)}、空きは {size(free)} です（{path}）。",
        (
            f"不要なファイルを消すか、空きが {size(needed)} 以上ある場所を --temporary に指定して、"
            "もう一度実行してください。",
        ),
    )


def disk_full(stage: str, path: Path, error: BaseException | None = None, raw: str = "") -> Problem:
    return Problem(
        "DISK_FULL",
        stage,
        f"書き込みの途中で、一時領域の空きがなくなりました（{path}）。",
        ("不要なファイルを消すか、空きの多い場所を --temporary に指定して、もう一度実行してください。",),
        raw=raw or (original(error) if error else ""),
    )


def busy(path: Path) -> Problem:
    return Problem(
        "BUSY",
        AREA,
        "別の復元処理が、同じ一時領域で動いています。同時には実行できません。",
        ("動いている処理が終わるのを待ってから、もう一度実行してください。",),
        raw=str(path),
    )


def unexpected(stage: str, error: BaseException) -> Problem:
    """ここに書いていない失敗。何が起きたかを調べられるように、途中経過を残す。"""
    return Problem(
        "UNEXPECTED",
        stage,
        f"想定していない問題が起きました（{type(error).__name__}）。",
        (
            "もう一度実行してください。途中のものは使われず、必要なところからやり直します。",
            "繰り返す場合は、原文と、実行した操作を控えてください。原因を調べる手掛かりになります。",
        ),
        raw="".join(traceback.format_exception(error))[-3000:].strip(),
    )


# --- 組み立てと確認 -------------------------------------------------------


def unpack_failed(release: str, file: str, detail: str) -> Problem:
    return Problem(
        "UNPACK_FAILED",
        UNPACK,
        f"版 {release} の配布物 {file} を展開できません（{detail}）。",
        ("もう一度実行してください。繰り返し失敗する場合は、{prepare}",),
    )


def install_failed(raw: str) -> Problem:
    return Problem(
        "INSTALL_FAILED",
        INSTALL,
        "JupyterLabと日本語パックを導入できませんでした。詳しい理由は原文にあります。",
        ("もう一度実行してください。繰り返し失敗する場合は、原文を控えてから、{prepare}",),
        raw=raw,
    )


def japanese_failed(details: Iterable[str], raw: str = "") -> Problem:
    return Problem(
        "JAPANESE_CHECK_FAILED",
        JAPANESE,
        "日本語で使えることを確かめられませんでした。" + "".join(f"{detail}。" for detail in details),
        ("もう一度実行してください。繰り返し失敗する場合は、{prepare}",),
        raw=raw,
    )


# --- 起動と終了 ---------------------------------------------------------


def port_in_use(label: str, port: int, option: str) -> Problem:
    return Problem(
        "PORT_IN_USE",
        PORT,
        f"{label}に使うポート {port} を、ほかのソフトが使っています。",
        (f"{option} {port + 1} のように、別の番号を付けて、もう一度実行してください。",),
    )


def start_failed(label: str, detail: str, raw: str) -> Problem:
    return Problem(
        "START_FAILED",
        START,
        f"{label}を起動できませんでした（{detail}）。",
        (
            "もう一度 {me} start を実行してください。",
            "繰り返し失敗する場合は、原文を控えてから、前の版に切り替えてください（{me} status で版を確かめられます）。",
        ),
        raw=raw,
    )


def after_going_back(release: str) -> tuple[str, ...]:
    """新しい版が起動せず、前の版 `release` に戻したときの、次の操作。"""
    return (
        "いまは前の版で使えます。新しい版をもう一度試すときは、{me} start を実行してください。",
        f"新しい版を準備し直すまでは、{{me}} start --release {release} を使うと、前の版のまま起動します。",
        "原文を控えてください。新しい版を直すときの手掛かりになります。",
    )


def notebooks_running(count: int) -> Problem:
    return Problem(
        "NOTEBOOKS_RUNNING",
        START,
        f"続けるにはJupyterLabを終了する必要がありますが、ノートブックの計算が{count}件動いています。",
        (
            "JupyterLabでノートブックを保存し、「カーネル」のメニューからカーネルを終了してから、"
            "もう一度実行してください。",
            "終了してよければ、{me} stop を実行してから、もう一度実行してください。",
        ),
    )


def ai_running(names: Iterable[str]) -> Problem:
    return Problem(
        "AI_RUNNING",
        START,
        f"続けるには管理画面を終了する必要がありますが、AIが動いています（{'、'.join(names)}）。"
        "終了すると、画面の会話は消えます。",
        (
            "そのまま使い続けるときは、いまと同じ版と種類（--mode gemma）を指定してください。",
            "終了してよければ、{me} stop を実行してから、もう一度実行してください。",
        ),
    )


def stop_failed(labels: Iterable[str]) -> Problem:
    return Problem(
        "STOP_FAILED",
        STOP,
        f"終了を確認できません：{'、'.join(labels)}",
        (
            "少し待ってから、もう一度 {me} stop を実行してください。",
            "変わらない場合は、PCでは再起動、PodではPodの停止で終了します。",
        ),
    )


def version_unusable(name: str, available: Iterable[str]) -> Problem:
    names = "、".join(available) or "ありません"
    return Problem(
        "VERSION_UNUSABLE",
        RELEASE,
        f"一時領域に、すぐに使える版 {name} がありません。復元済みの版：{names}",
        ("復元元から作り直すには、{me} start --release 版の名前 を実行してください。",),
    )


def nothing_restored(path: Path) -> Problem:
    return Problem(
        "NOTHING_RESTORED",
        RELEASE,
        f"一時領域 {path} に、復元した環境がありません。",
        ("{me} start を実行してください。",),
    )


def settings_not_saved(path: Path, detail: str, raw: str = "") -> Problem:
    return Problem(
        "SETTINGS_NOT_SAVED",
        SETTINGS,
        f"設定を {path} に控えられませんでした（{detail}）。",
        ("永続領域が接続されていて、書き込めるかを確かめてから、もう一度実行してください。",),
        raw=raw,
    )
