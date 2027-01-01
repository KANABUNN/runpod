"""起動時に決めるモード。

指定しなければデモで動く。起動した後に、画面や要求から変えることはできない。
アプリの識別名もモードごとに分け、片方をもう片方と取り違えないようにする。
"""

from enum import StrEnum


class Mode(StrEnum):
    # 架空のデータで動く。推論も、外への接続もしない
    DEMO = "demo"
    # Podの中で動く Gemma 4 31B IT と会話する
    GEMMA = "gemma"


APP_IDS = {
    Mode.DEMO: "runpod-manager-demo",
    Mode.GEMMA: "runpod-manager-gemma",
}

MODE_LABELS = {
    Mode.DEMO: "デモ・実機未接続",
    Mode.GEMMA: "実モデル用",
}


def mode_of(app_id: object) -> Mode | None:
    """識別名からモードを調べる。この管理画面のものでなければ None。"""
    return next((mode for mode, name in APP_IDS.items() if name == app_id), None)
