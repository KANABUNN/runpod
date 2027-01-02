"""すべてのテストを並行して実行し、結果を表にまとめる。

    python -m tests.run_all            すべて（Chromeを使う試験を含む。2分半ほど）
    python -m tests.run_all --unit     単体テストだけ（30秒ほど）
    python -m tests.run_all --report   結果を docs/試験結果.md にも書き出す
    python -m tests.run_all --restored 版のフォルダー
                                       復元した管理画面を対象に、Chromeを使う試験をする

終了コードは、すべて合格なら0、不合格があれば1。Chromeを使えないなど、試験環境の問題で
確かめられなかった項目があれば2で、理由と一緒に記録する（合格には数えない）。
"""

import argparse
import importlib
import inspect
import json
import os
import platform
import re
import subprocess
import sys
import time
import traceback
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

from tests.e2e.cdp import Chrome, ChromeUnavailable, environment_problem
from tests.e2e.screen import RESTORED

PROJECT = Path(__file__).resolve().parents[1]
REPORT = PROJECT / "docs" / "試験結果.md"
UNIT = "tests.unit"
BROWSER_MODULES = (
    "tests.e2e.test_acceptance",
    "tests.e2e.test_layout",
    "tests.e2e.test_details",
    "tests.e2e.test_theme",
    "tests.e2e.test_attachments",
    "tests.e2e.test_saving",
    "tests.e2e.test_old_screens",
    "tests.e2e.test_live",
)
# 大半は模擬処理の待ち時間なので、CPUの半分まで、最大8件を並行させる
PARALLEL = max(2, min(8, (os.cpu_count() or 4) // 2))
# 長くかかるものから始めると、最後に1件だけを待つ時間がなくなり、全体が早く終わる
LONGEST = (
    "NotWritten", "Scenes", "T07Image", "WithoutPicker", "T07MusicAndScore", "T11Sending", "OldFilesList",
    "Trouble", "Images", "DefaultIsDemo", "Replies", "LookPc",
    "Cancelled", "OldStopDialog", "T14Controls", "T14Between", "T04Failures", "PreviewCleanup", "T07ChatAndVoice",
    "T03Reservation",
)  # fmt: skip
# 番号を付けた試験を載せる表。番号の頭、見出し、説明
TABLES = (
    (
        "T",
        "合格条件 T01〜T15",
        "T01〜T08は第1回、T09〜T15は第2回の依頼書の合格条件です。"
        "「画面」は実際のChromeをマウス・キーボード・タッチで操作した試験、"
        "「内部」は画面と同じAPIを使った単体テストです。",
    ),
    (
        "レビュー",
        "第2回レビューの修正候補",
        "1は添付できなかった画像の案内、2は不要になったプレビューの解放、3は自動配色の説明です。",
    ),
    (
        "保存",
        "「手元に保存済み」の判定",
        "01は再現試験、02は正常保存、03は保存取り消し、04は書き込み失敗、05は保存中の履歴更新、"
        "06はZIP内の一部だけ更新、07は最新の履歴を再保存、08は手動停止、09はアイドル停止、"
        "10は確かめられない経路・通信断・タブを閉じた場合、11は「保存不要」などの従来の選択、"
        "12は更新される前の画面で選んだ「保存不要」、13はデモの初期化の前に表示した画面からの操作、"
        "14は保存名の案内と種類欄です。"
        "画面を出さないChromeではOSの保存ダイアログを開けないため、「画面」の試験では保存先を選ぶところだけを"
        "差し替え、ブラウザーの中の保存領域へ書き込んでいます。",
    ),
    (
        "復元",
        "日本語環境と管理画面の復元",
        "01は初回起動、02は停止後の再作成、03はそのままの再実行、04は復元元の欠落・誤指定、"
        "05は容量不足・破損・中断、06は日本語表示、07は既存機能と隔離です。"
        "ここに載せるのは、数十KBの小さな一式を使い、JupyterLabの導入と起動を差し替えた単体テストです。"
        "本物の一式を使う通し試験の結果は [復元試験結果.md](復元試験結果.md) にあります。",
    ),
    (
        "第4回T",
        "実モデル接続の受入試験（第4回 T01〜T12）",
        "第4回の依頼書の合格条件です。本物のモデルの代わりに、`rehearsal/chat` の模擬の推論サーバーを"
        "本番と同じ手順で起動し、127.0.0.1 の中だけで通信しています。返答は「模擬試験の返答」で、"
        "本物のモデルの品質、速度、VRAMの使用量は確かめていません。",
    ),
    (
        "第4回修正",
        "第4回レビューの修正（A・B・C）",
        "Aは、モデルの準備が失敗したときの案内に、元の取得対象（`--only`）が残ること、"
        "Bは、新しい版を永続領域に加えるときに、照合表を最後に置くこと、"
        "Cは、照合が合わない対象を「使える状態」と示さず、起動を控えるように示すことです。"
        "AとCは、127.0.0.1 の中だけで動く代わりの配布元を、Bは、このPCのフォルダーを使っています。"
        "Bのうち、0.3.1の本物の入口と、本物のマウントを使う試験は [復元試験結果.md](復元試験結果.md) にあります。",
    ),
)
MARK = "@@result "
WORDS = {
    "passed": "合格",
    "failed": "不合格",
    "blocked": "未確認（試験環境の問題）",
    "skipped": "対象外の環境",
}

Row = dict[str, Any]


# --- 子プロセス：1まとまりを実行し、結果を1件ずつ書き出す ----------------


class Recorder(unittest.TestResult):
    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        self._outcome, self._detail = "passed", ""
        self._started = time.perf_counter()

    def stopTest(self, test: unittest.TestCase) -> None:
        seconds = time.perf_counter() - self._started
        self._write(test.id(), test.shortDescription() or test.id(), seconds)
        super().stopTest(test)

    def _write(self, test_id: str, title: str, seconds: float) -> None:
        row = {"id": test_id, "title": title, "outcome": self._outcome, "detail": self._detail}
        print(MARK + json.dumps({**row, "seconds": round(seconds, 2)}), flush=True)

    def _failed(self, test: Any, error: Any) -> None:
        if isinstance(error[1], ChromeUnavailable):
            self._not_confirmed("blocked", str(error[1]))
            return
        self._outcome = "failed"
        self._detail += f"{test}\n" + "".join(traceback.format_exception(*error)[-3:])

    def _not_confirmed(self, outcome: str, reason: str) -> None:
        """確かめられなかった理由を残す。同じ試験で先に見つけた不合格は、隠さない。"""
        if self._outcome != "failed":
            self._outcome, self._detail = outcome, reason

    def addFailure(self, test: Any, err: Any) -> None:
        if isinstance(test, unittest.TestCase):
            self._failed(test, err)
        else:
            self._outside_test(test, err)

    addError = addFailure

    def addSubTest(self, test: Any, subtest: Any, err: Any) -> None:
        if err is not None:
            self._failed(subtest, err)

    def addSkip(self, test: Any, reason: str) -> None:
        if isinstance(test, unittest.TestCase):
            self._not_confirmed("skipped", reason)
        else:
            self._outcome, self._detail = "skipped", reason
            self._write(str(test), f"{test}：{reason}", 0)

    def _outside_test(self, test: Any, error: Any) -> None:
        """準備や後片付けでの失敗。"""
        self._outcome, self._detail = "passed", ""
        self._failed(test, error)
        self._write(str(test), str(test), 0)


def run_child(name: str) -> None:
    unittest.defaultTestLoader.loadTestsFromName(name).run(Recorder())


def not_run(name: str, reason: str) -> list[Row]:
    """実行できなかった試験を、どの項目が未確認なのか分かるように1件ずつ並べる。"""
    return [
        {
            "id": test.id(),
            "title": test.shortDescription() or test.id(),
            "outcome": "blocked",
            "detail": reason,
            "seconds": 0,
            "group": name,
        }
        for test in unittest.defaultTestLoader.loadTestsFromName(name)
    ]


# --- 親プロセス：まとまりごとに並行して動かす ------------------------------


def unit_groups() -> list[str]:
    names = sorted(path.stem for path in (PROJECT / "tests" / "unit").glob("test_*.py"))
    # 起動と終了を実際に行うものは長くかかるため、先に始める
    names.sort(key=lambda name: not name.startswith(("test_restore_", "test_live_")))
    return [f"{UNIT}.{name}" for name in names]


def browser_groups() -> list[str]:
    names = []
    for module_name in BROWSER_MODULES:
        module = importlib.import_module(module_name)
        for name, value in inspect.getmembers(module, inspect.isclass):
            own = value.__module__ == module_name and issubclass(value, unittest.TestCase)
            if own and unittest.defaultTestLoader.getTestCaseNames(value):
                names.append(f"{module_name}.{name}")
    order = {name: place for place, name in enumerate(LONGEST)}
    return sorted(names, key=lambda name: order.get(name.rsplit(".", 1)[1], len(order)))


def child_command(name: str) -> list[str]:
    return ["-X", "utf8", "-m", "tests.run_all", "--child", name]


def run_group(name: str, command: list[str] | None = None) -> tuple[list[Row], str]:
    """1まとまりを子プロセスで実行し、結果と、そのほかの表示を返す。"""
    done = subprocess.run(
        command or [sys.executable, *child_command(name)],
        cwd=PROJECT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    rows, others = [], []
    for line in done.stdout.splitlines():
        if line.startswith(MARK):
            rows.append(json.loads(line.removeprefix(MARK)))
        else:
            others.append(line)
    shown = "\n".join(others)
    if done.returncode or not rows:
        detail = (shown + done.stderr)[-2000:]
        rows.append({"id": name, "title": name, "outcome": "failed", "detail": detail, "seconds": 0})
    return [{**row, "group": UNIT if name.startswith(f"{UNIT}.") else name} for row in rows], shown


def number_of(row: Row) -> str | None:
    """説明の先頭に書いた、合格条件やレビューなどの番号。"""
    found = re.match(r"(T\d\d|レビュー\d|保存\d\d|復元\d\d|第4回T\d\d|第4回修正[ABC])：", row["title"])
    return found.group(1) if found else None


def count(rows: list[Row]) -> str:
    passed = sum(row["outcome"] == "passed" for row in rows)
    text = f"{len(rows)}件中 {passed}件合格"
    for outcome in ("failed", "blocked", "skipped"):
        if found := sum(row["outcome"] == outcome for row in rows):
            text += f"、{WORDS[outcome]} {found}件"
    return text


def report(rows: list[Row], seconds: float) -> str:
    unit = [row for row in rows if row["group"] == UNIT]
    browser = [row for row in rows if row["group"] != UNIT]
    with_chrome = "Chromeは使用していません"
    if any(row["outcome"] != "blocked" for row in browser):
        with Chrome() as chrome:
            with_chrome = chrome.version
    lines = [
        "# 試験結果",
        "",
        "`python -m tests.run_all --report` が書き出した、自動テストの実行記録です。",
        "",
        f"- 実行日時：{datetime.now().astimezone():%Y年%m月%d日 %H:%M:%S}",
        f"- 環境：{platform.system()} {platform.version()}、Python {platform.python_version()}、{with_chrome}",
        f"- 所要時間：{seconds:.0f}秒（{PARALLEL}件ずつ並行）",
        f"- 単体テスト：{count(unit)}",
        f"- Chromeを操作する試験：{count(browser)}",
        "",
        *unconfirmed(rows),
    ]
    for head, title, note in TABLES:
        numbered = [row for row in rows if (number_of(row) or "").startswith(head)]
        lines += [f"## {title}", "", note, "", "| 番号 | 方法 | 結果 | 確かめた内容 | 秒 |", "|---|---|---|---|--:|"]
        for row in sorted(numbered, key=lambda r: (number_of(r), r["group"] == UNIT, r["id"])):
            way = "内部" if row["group"] == UNIT else "画面"
            what = row["title"].split("：", 1)[1]
            lines.append(
                f"| {number_of(row)} | {way} | {WORDS[row['outcome']]} | {what} | {row['seconds']:.1f} |"
            )
        lines.append("")
    others = [row for row in rows if not number_of(row)]
    lines += ["## そのほかの試験", "", "| 方法 | 結果 | 確かめた内容 |", "|---|---|---|"]
    for row in sorted(others, key=lambda r: (r["group"] == UNIT, r["id"])):
        way = "内部" if row["group"] == UNIT else "画面"
        lines.append(f"| {way} | {WORDS[row['outcome']]} | {row['title']} |")
    return "\n".join(lines) + "\n"


def unconfirmed(rows: list[Row]) -> list[str]:
    """確かめられなかった項目と、その理由。すべて実施できたときも、そのことを書く。"""
    left = [row for row in rows if row["outcome"] in ("blocked", "skipped")]
    lines = ["## 未確認の項目", ""]
    if not left:
        return [*lines, "ありません。すべての試験を実施しました。", ""]
    return [*lines, *(f"- {row['title']}：{row['detail']}" for row in left), ""]


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m tests.run_all")
    parser.add_argument("--unit", action="store_true", help="単体テストだけを実行する")
    parser.add_argument("--report", action="store_true", help="結果を docs/試験結果.md に書き出す")
    parser.add_argument("--restored", type=Path, metavar="フォルダー", help="復元した版のフォルダー。その管理画面を試験する")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        run_child(args.child)
        return 0

    if args.restored:
        os.environ[RESTORED] = str(args.restored.resolve(strict=True))
    started = time.perf_counter()
    rows: list[Row] = []
    groups = [] if args.unit else browser_groups()
    if groups and (problem := environment_problem()):
        print(f"試験環境の問題で、Chromeを操作する試験を実施できません：{problem}\n", flush=True)
        rows = [row for name in groups for row in not_run(name, problem)]
        groups = []
    with ThreadPoolExecutor(PARALLEL) as pool:
        for future in as_completed([pool.submit(run_group, name) for name in [*groups, *unit_groups()]]):
            result, _ = future.result()
            rows += result
            for row in result:
                if row["group"] != UNIT or row["outcome"] != "passed":
                    print(f"{WORDS[row['outcome']]}　{row['title']}（{row['seconds']:.1f}秒）", flush=True)
                if row["outcome"] in ("failed", "blocked"):
                    print(row["detail"], flush=True)
    seconds = time.perf_counter() - started
    print(f"\n単体テスト：{count([r for r in rows if r['group'] == UNIT])}")
    if not args.unit:
        print(f"Chromeを操作する試験：{count([r for r in rows if r['group'] != UNIT])}")
    print(f"所要時間：{seconds:.0f}秒")
    if args.report:
        REPORT.write_text(report(rows, seconds), encoding="utf-8", newline="\n")
        print(f"書き出しました：{REPORT.relative_to(PROJECT)}")
    outcomes = {row["outcome"] for row in rows}
    return 1 if "failed" in outcomes else 2 if "blocked" in outcomes else 0


if __name__ == "__main__":
    sys.exit(main())
