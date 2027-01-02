"""本物の一式を使う復元の通し試験を実行し、測った時間や容量と一緒にまとめる。

    python -m tests.run_restoration                   このPCで実行できるものすべて（4分ほど）
    python -m tests.run_restoration --only windows    1つの環境だけ（windows、linux、docker）
    python -m tests.run_restoration --report          結果を docs/復元試験結果.md にも書き出す
    python -m tests.run_restoration --shots           画面の画像も docs/screenshots/ に撮り直す

どれも専用の一時フォルダーと空いているポートを使い、終わったら終了させて消す。
先に `python -m rehearsal prepare --linux` で、配布物を取得しておく。試験中は取得しない。
時間を測る試験は、ほかの試験の影響を受けないように、1つだけで先に実行する。
"""

import argparse
import json
import os
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from prepare.__main__ import DOWNLOADS
from prepare.fetch import fetch
from prepare.sources import Sources
from restore.problems import Problem
from tests.e2e.cdp import Chrome, environment_problem
from tests.restoration import linux
from tests.restoration.support import FACT, SHOTS
from tests.run_all import PROJECT, WORDS, Row, count, not_run, number_of, run_group, unconfirmed

REPORT = PROJECT / "docs" / "復元試験結果.md"
_WINDOWS = "tests.restoration.test_windows"
_LINUX = "tests.restoration.test_linux"
_DOCKER = "tests.restoration.test_docker"
# 時間を測る試験。ほかと並行させない
TIMED = {
    "windows": f"{_WINDOWS}.Lifecycle",
    "linux": f"{_LINUX}.Isolated",
    "docker": f"{_DOCKER}.WithoutPython",
}
OTHERS = {
    "windows": [
        f"{_WINDOWS}.{name}" for name in ("Faults", "Interrupted", "InterruptedLate", "BrokenUpdate", "Reset", "ChatMode")
    ],
    "linux": [f"{_LINUX}.{name}" for name in ("Faults", "Interrupted", "NewRelease", "Screens", "ChatMode")],
    "docker": [f"{_DOCKER}.{name}" for name in ("AtStartup", "Update", "InterruptedUpdate")],
}
NAMES = {"windows": "Windows", "linux": "WSL", "docker": "Docker"}
TITLES = {
    "復元01": "初回起動",
    "復元02": "停止後の再作成を模擬",
    "復元03": "そのまま再実行",
    "復元04": "復元元の欠落・誤指定",
    "復元05": "容量不足・配布物の破損・処理中断",
    "復元06": "日本語表示",
    "復元07": "既存機能と隔離",
    "第4回T11": "実モデル用の画面、会話AIの終了、前の版との行き来",
    "第4回修正B": "新しい版を永続領域に加える",
}
KINDS = """
| 項目 | 区別 | 内容 |
|---|---|---|
| 復元にかかった時間と、復元後の容量 | 実測 | このPCでの値。ボリュームや回線の速さは含まない |
| 必要な空き容量 | 見積もり | 配布物の写し、展開後、導入後の大きさに、ゆとりを加えた値。復元を始める前の点検に使う |
| 復元元の接続 | Windowsは模擬、WSLとDockerは本物のマウント | WSLはメモリー上のディスク、Dockerは読み取り専用で接続したこのPCのフォルダー。Global Volumeではない |
| 一時ディスクが空になること | 模擬 | WindowsとWSLはフォルダーを空にする。Dockerはコンテナーを消して作り直す |
| 容量不足 | Windowsは模擬、WSLは実際に発生 | WSLでは300 MiBのディスクと、途中で残りを埋めたディスクを使った |
| 読み取り不能、破損、強制終了 | 実際に発生 | 権限を外す、ファイルを切り詰める・1文字変える、処理を強制終了する |
| モデル | 模擬 | 名前と大きさだけのダミーのファイル。会話の試験では、数KBの代わりのモデル |
| 推論サーバー（llama-server） | 模擬 | 試験用の小さなサーバー。展開、起動、応答の確認、終了の手順は本番と同じ。返答は「模擬試験の返答」 |
| 前の版（0.3.1） | 実物と同じソース | 基準コミットのソースと準備の処理で、手元で作ったもの。実機にある一式そのものではない |
| GPU | 模擬 | 画面にはNVIDIA A40として表示する。実物は使っていない |
"""


UNTESTED = """## このPCでは確かめられないこと

次の項目は、この試験の対象に入っていません。実機での確認が必要です。

- 本物のGlobal Volume：読み取りの速さ、書き込みや一覧の反映の遅れ、`check` や `save-settings` の動き
- 本物のPod：起動コマンドからの呼び出し、停止と再開、一時ディスクの実際の空き、使うイメージとの相性
- GPU：NVIDIA A40として認識されることと、メモリーの容量。復元処理の `check` では調べないため、別に確かめる
- CUDAを使うソフト。本物の llama-server の起動、GPUへの読み込み、終了後のVRAMの解放
- 本物のモデルの取得と、永続領域からの読み込み
- 外から画面を開くための、Runpodの接続経路と認証
"""


def problem_of(place: str) -> str | None:
    """この環境で試験できない理由。"""
    if place == "windows":
        return "Windowsではない" if os.name != "nt" else environment_problem()
    return linux.problem() if place == "linux" else linux.docker_problem()


def place_of(group: str) -> str:
    return next(place for place, names in OTHERS.items() if group in (TIMED[place], *names))


def run(name: str) -> tuple[list[Row], dict[str, str]]:
    """1まとまりを実行し、結果を表示して、測った値と一緒に返す。"""
    # 画面を開く試験だけはWindowsの側で、ほかのLinuxの試験は専用の名前空間の中で動かす
    inside = place_of(name) == "linux" and not name.endswith(".Screens")
    rows, shown = run_group(name, linux.isolated(name) if inside else None)
    facts = [json.loads(line.removeprefix(FACT)) for line in shown.splitlines() if line.startswith(FACT)]
    for row in rows:
        print(f"{WORDS[row['outcome']]}　{NAMES[place_of(name)]}　{row['title']}（{row['seconds']:.1f}秒）", flush=True)
        if row["outcome"] in ("failed", "blocked"):
            print(row["detail"], flush=True)
    return rows, {fact["key"]: fact["value"] for fact in facts}


def processor() -> str:
    if os.name != "nt":
        return platform.processor() or platform.machine()
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()


def environments(rows: list[Row]) -> list[str]:
    """実際に試験した環境の説明。"""
    tested = {place_of(row["group"]) for row in rows if row["outcome"] != "blocked"}
    lines = []
    if "windows" in tested:
        with Chrome() as chrome:
            version = chrome.version
        lines.append(f"| Windows | {platform.system()} {platform.version()}、Python {platform.python_version()}、{version} |")
    if "linux" in tested:
        lines.append(f"| WSL | {linux.describe()}。Chromeで開く1件と、`reset` の確認の1件のほかは、ネットワークのない専用の名前空間 |")
    if "docker" in tested:
        lines.append(f"| Docker | {linux.describe_docker()}。ネットワークなし、Pythonなし |")
    return [f"PCの処理装置は {processor()} です。", "", "| 環境 | 内容 |", "|---|---|", *lines]


def measured(facts: dict[str, str]) -> list[str]:
    """「環境／項目」で記録した値を、項目ごとの表にする。"""
    places = [name for name in NAMES.values() if any(key.startswith(f"{name}／") for key in facts)]
    items = dict.fromkeys(key.split("／", 1)[1] for key in facts)
    lines = [f"| 項目 | {' | '.join(places)} |", f"|---|{'---|' * len(places)}"]
    for item in items:
        name = item.replace("初回の内訳／", "　うち、")
        lines.append(f"| {name} | {' | '.join(facts.get(f'{place}／{item}', '—') for place in places)} |")
    return lines


def report(rows: list[Row], facts: dict[str, str], seconds: float) -> str:
    lines = [
        "# 復元試験結果",
        "",
        "`python -m tests.run_restoration --report` が書き出した、本物の一式を使う通し試験の実行記録です。",
        "小さな一式を使う単体テストの結果は [試験結果.md](試験結果.md) にあります。",
        "",
        f"- 実行日時：{datetime.now().astimezone():%Y年%m月%d日 %H:%M:%S}",
        f"- 結果：{count(rows)}",
        f"- 所要時間：{seconds:.0f}秒",
        "",
        "## 試験環境",
        "",
        *environments(rows),
        "",
        "## 実測・模擬・見積もりの区別",
        KINDS,
        "## 測った時間と容量",
        "",
        "ほかの試験を止めて、1回ずつ測りました。配布物は取得済みで、取得にかかる時間は含みません。",
        "",
        *measured(facts),
        "",
        UNTESTED,
        *(line.replace("## 未確認の項目", "## 実施できなかった試験") for line in unconfirmed(rows)),
    ]
    for number, title in TITLES.items():
        lines += [f"## {number}：{title}", "", "| 環境 | 結果 | 確かめた内容 | 秒 |", "|---|---|---|--:|"]
        for row in rows:
            if number_of(row) == number:
                what = row["title"].split("：", 1)[1]
                lines.append(f"| {NAMES[place_of(row['group'])]} | {WORDS[row['outcome']]} | {what} | {row['seconds']:.1f} |")
        lines.append("")
    others = [row for row in rows if number_of(row) not in TITLES]
    if others:
        lines += ["## 準備と後片付け", "", *(f"- {WORDS[row['outcome']]}：{row['title']}　{row['detail']}" for row in others), ""]
    return "\n".join(lines)


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m tests.run_restoration")
    parser.add_argument("--only", choices=OTHERS, action="append", help="試験する環境")
    parser.add_argument("--report", action="store_true", help="結果を docs/復元試験結果.md に書き出す")
    parser.add_argument("--shots", action="store_true", help="画面の画像を docs/screenshots/ に撮り直す")
    options = parser.parse_args()
    if options.shots:
        os.environ[SHOTS] = "1"
    try:
        fetch(Sources().items(["linux-x86_64", "windows-amd64"]), DOWNLOADS, offline=True)
    except Problem as problem:
        print(f"{problem.cause}\n先に python -m rehearsal prepare --linux を実行して、配布物を取得してください。")
        return 2

    started = time.perf_counter()
    rows: list[Row] = []
    facts: dict[str, str] = {}
    first, rest = [], []
    for place in options.only or OTHERS:
        groups = [TIMED[place], *OTHERS[place]]
        if problem := problem_of(place):
            print(f"{NAMES[place]} の試験を実施できません：{problem}", flush=True)
            rows += [row for name in groups for row in not_run(name, problem)]
            continue
        first.append(TIMED[place])
        rest += OTHERS[place]

    with ThreadPoolExecutor(max(1, len(rest))) as pool:
        for found, measured in [*map(run, first), *pool.map(run, rest)]:
            rows += found
            facts |= measured
    seconds = time.perf_counter() - started
    for key, value in facts.items():
        print(f"{key}：{value}")
    print(f"\n{count(rows)}（{seconds:.0f}秒）")
    if options.report:
        REPORT.write_text(report(rows, facts, seconds), encoding="utf-8", newline="\n")
        print(f"書き出しました：{REPORT.relative_to(PROJECT)}")
    outcomes = {row["outcome"] for row in rows}
    return 1 if "failed" in outcomes else 2 if "blocked" in outcomes else 0


if __name__ == "__main__":
    sys.exit(main())
