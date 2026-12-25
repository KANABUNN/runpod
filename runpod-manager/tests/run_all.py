"""すべてのテストを並行して実行し、結果を表にまとめる。

    python -m tests.run_all            すべて（Chromeを使う試験を含む。1分あまり）
    python -m tests.run_all --unit     単体テストだけ（数秒）
    python -m tests.run_all --report   結果を docs/試験結果.md にも書き出す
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

from tests.e2e.cdp import Chrome, find_chrome

PROJECT = Path(__file__).resolve().parents[1]
REPORT = PROJECT / "docs" / "試験結果.md"
UNIT = "tests.unit"
BROWSER_MODULES = ("tests.e2e.test_acceptance", "tests.e2e.test_layout")
# 大半は模擬処理の待ち時間なので、CPUの半分まで、最大6件を並行させる
PARALLEL = max(2, min(6, (os.cpu_count() or 4) // 2))
MARK = "@@result "
WORDS = {"passed": "合格", "failed": "不合格", "skipped": "未実施"}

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
        self._outcome = "failed"
        self._detail += f"{test}\n" + "".join(traceback.format_exception(*error)[-3:])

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
        self._outcome, self._detail = "skipped", reason
        if not isinstance(test, unittest.TestCase):
            self._write(str(test), f"{test}：{reason}", 0)

    def _outside_test(self, test: Any, error: Any) -> None:
        """準備や後片付けでの失敗。"""
        self._outcome, self._detail = "failed", "".join(traceback.format_exception(*error))
        self._write(str(test), str(test), 0)


def run_child(name: str) -> None:
    loader = unittest.defaultTestLoader
    if name == UNIT:
        suite = loader.discover(str(PROJECT / "tests" / "unit"), top_level_dir=str(PROJECT))
    else:
        suite = loader.loadTestsFromName(name)
    suite.run(Recorder())


# --- 親プロセス：まとまりごとに並行して動かす ------------------------------


def browser_groups() -> list[str]:
    names = []
    for module_name in BROWSER_MODULES:
        module = importlib.import_module(module_name)
        for name, value in inspect.getmembers(module, inspect.isclass):
            own = value.__module__ == module_name and issubclass(value, unittest.TestCase)
            if own and unittest.defaultTestLoader.getTestCaseNames(value):
                names.append(f"{module_name}.{name}")
    return names


def run_group(name: str) -> list[Row]:
    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "tests.run_all", "--child", name],
        cwd=PROJECT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
    )
    lines = done.stdout.splitlines()
    rows = [json.loads(line.removeprefix(MARK)) for line in lines if line.startswith(MARK)]
    if done.returncode or not rows:
        detail = (done.stdout + done.stderr)[-2000:]
        rows.append({"id": name, "title": name, "outcome": "failed", "detail": detail, "seconds": 0})
    return [{**row, "group": name} for row in rows]


def number_of(row: Row) -> str | None:
    """説明の先頭に書いた合格条件の番号。"""
    found = re.match(r"(T0\d)：", row["title"])
    return found.group(1) if found else None


def count(rows: list[Row]) -> str:
    passed = sum(row["outcome"] == "passed" for row in rows)
    text = f"{len(rows)}件中 {passed}件合格"
    for outcome in ("failed", "skipped"):
        if found := sum(row["outcome"] == outcome for row in rows):
            text += f"、{WORDS[outcome]} {found}件"
    return text


def report(rows: list[Row], seconds: float) -> str:
    unit = [row for row in rows if row["group"] == UNIT]
    browser = [row for row in rows if row["group"] != UNIT]
    with_chrome = "使用していません"
    if browser and find_chrome():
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
        "## 合格条件 T01〜T08",
        "",
        "「画面」は実際のChromeをマウスとキーボードで操作した試験、「内部」は画面と同じAPIを使った単体テストです。",
        "",
        "| 番号 | 方法 | 結果 | 確かめた内容 | 秒 |",
        "|---|---|---|---|--:|",
    ]
    numbered = [row for row in rows if number_of(row)]
    for row in sorted(numbered, key=lambda r: (number_of(r), r["group"] == UNIT, r["id"])):
        way = "内部" if row["group"] == UNIT else "画面"
        title = row["title"].split("：", 1)[1]
        lines.append(
            f"| {number_of(row)} | {way} | {WORDS[row['outcome']]} | {title} | {row['seconds']:.1f} |"
        )
    others = [row for row in rows if not number_of(row)]
    lines += ["", "## そのほかの試験", "", "| 方法 | 結果 | 確かめた内容 |", "|---|---|---|"]
    for row in sorted(others, key=lambda r: (r["group"] == UNIT, r["id"])):
        way = "内部" if row["group"] == UNIT else "画面"
        lines.append(f"| {way} | {WORDS[row['outcome']]} | {row['title']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m tests.run_all")
    parser.add_argument("--unit", action="store_true", help="単体テストだけを実行する")
    parser.add_argument("--report", action="store_true", help="結果を docs/試験結果.md に書き出す")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        run_child(args.child)
        return 0

    started = time.perf_counter()
    groups = [UNIT] if args.unit else [*browser_groups(), UNIT]
    rows: list[Row] = []
    with ThreadPoolExecutor(PARALLEL) as pool:
        for future in as_completed([pool.submit(run_group, name) for name in groups]):
            result = future.result()
            rows += result
            for row in result:
                if row["group"] != UNIT or row["outcome"] != "passed":
                    print(f"{WORDS[row['outcome']]}　{row['title']}（{row['seconds']:.1f}秒）", flush=True)
                if row["outcome"] == "failed":
                    print(row["detail"], flush=True)
    seconds = time.perf_counter() - started
    print(f"\n単体テスト：{count([r for r in rows if r['group'] == UNIT])}")
    if not args.unit:
        print(f"Chromeを操作する試験：{count([r for r in rows if r['group'] != UNIT])}")
    print(f"所要時間：{seconds:.0f}秒")
    if args.report:
        REPORT.write_text(report(rows, seconds), encoding="utf-8", newline="\n")
        print(f"書き出しました：{REPORT.relative_to(PROJECT)}")
    return int(any(row["outcome"] == "failed" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
