"""コマンドの指定と、失敗したときの案内。"""

import ast
import errno
import inspect
import io
import json
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from itertools import product
from pathlib import Path
from unittest import mock

import prepare.__main__ as prepare
import rehearsal.__main__ as rehearsal
from restore import cli, problems
from restore.japanese import MENU, _font_search, characters, common_characters, configure, examine
from restore.machine import Machine
from restore.problems import Problem
from restore.report import OK, Report, pad
from restore.runtime import Runtime
from tests.restoring import Restoring, without_real_software

RESTORE = Path(cli.__file__).parent
JAPANESE = re.compile(r"[ぁ-んァ-ン一-龥]")


class Guidance(unittest.TestCase):
    def test_every_problem_is_complete(self) -> None:
        """復元04・復元05：どの失敗にも、工程、原因、次の操作が日本語で書いてある"""
        samples = {
            "path": Path("場所"), "area": Path("一時"), "source": Path("元"), "error": OSError(5, "I/O error"),
            "labels": ["管理画面"], "names": ["会話・画像認識"], "available": ["0001-1"], "unfinished": ["0002-2"], "details": ["理由"],
        }  # fmt: skip
        made = []
        base = ["start", "--persistent", "場所", "--temporary", "一時", "--volume-id", "ab12"]
        ways = {
            "Pod": (cli.Session(cli._parse([*base, "--entry", "restore.sh"])), cli._parser()),
            "予行演習": (cli.Session(cli._parse([*base, "--called-as", "rehearsal.ps1"])), rehearsal._parser()),
        }
        for name, function in inspect.getmembers(problems, inspect.isfunction):
            wanted = inspect.signature(function)
            if wanted.return_annotation is not Problem:
                continue
            arguments = [
                samples.get(p.name, 100 if p.annotation in (int, object) else "見本")
                for p in wanted.parameters.values()
                if p.default is inspect.Parameter.empty
            ]
            with self.subTest(problem=name):
                problem = function(*arguments)
                made.append(problem.code)
                self.assertRegex(problem.cause, JAPANESE)
                self.assertRegex(problem.stage, JAPANESE)
                self.assertTrue(problem.next, "次の操作がありません")
                for line, (way, (session, parser)) in product(problem.next, ways.items()):
                    shown = cli.fit(line, session._me, rehearsal=way == "予行演習")
                    self.assertRegex(shown, JAPANESE)
                    self.assertNotRegex(shown, r"[{}]|。。|、。")
                    self.assertTrue(shown.endswith("。"), shown)
                    if (name, way) == ("source_not_mounted", "予行演習"):
                        continue  # 予行演習では、マウントを確かめない
                    # 案内に出てくる項目は、その呼び出し方で、実際に使えるもの
                    options = set(re.findall(r"--[a-z][a-z-]*", shown.replace(session._me, "")))
                    self.assertLessEqual(options, set(re.findall(r"--[a-z][a-z-]*", parser.format_help())), way)
        self.assertGreater(len(made), 30)
        self.assertEqual(len(made), len(set(made)), "同じ記号の失敗があります")

    def test_command_in_the_guidance_can_be_copied(self) -> None:
        """案内に出る操作は、そのまま貼り付けて実行できる形にする"""
        place = str(Path("/永続 領域").absolute())
        area = str(Path("/opt/ai").absolute())
        base = ["start", "--persistent", place, "--temporary", area, "--volume-id", "ab12"]
        session = cli.Session(cli._parse([*base, "--entry", "/永続 領域/setup/restore.sh"]))
        self.assertEqual(
            session._me,
            f'sh "/永続 領域/setup/restore.sh" --persistent "{place}" --temporary {area} --volume-id ab12',
        )
        session = cli.Session(cli._parse([*base, "--rehearsal", "--called-as", ".\\rehearsal.ps1"]))
        self.assertEqual(cli.fit("{me} stop", session._me, rehearsal=True), ".\\rehearsal.ps1 stop")
        self.assertIn(".\\rehearsal.ps1 prepare を実行して", cli.fit("まだなら、{prepare}", session._me, rehearsal=True))


class Options(unittest.TestCase):
    def refused(self, *arguments: str) -> str:
        shown = io.StringIO()
        with redirect_stderr(shown), self.assertRaises(SystemExit) as caught:
            cli._parse(arguments)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("指定が正しくありません", shown.getvalue())
        return shown.getvalue()

    def test_wrong_options(self) -> None:
        """決めた形の指定だけを受け付ける。任意のコマンドや、版の名前に見せかけた場所は渡せない"""
        area = ("--temporary", "x")
        self.refused("start")
        self.assertIn("--volume-id", self.refused("start", *area))
        self.refused("start", *area, "--persistent", "x")
        self.refused("switch", *area)
        self.refused("status", "0001-1", *area)
        self.refused("rm", *area)
        self.refused("stop", "--temporary", " ")
        for version in ("../0001-1", "0001-1/../..", "0001", "0001-1 x", "0001-", "-1"):
            self.refused("switch", version, *area)
        for port in ("80", "70000", "x", "-1", "８８９０x"):
            self.refused("status", *area, "--manager-port", port)
        for value in ("", "a", "a b", "x" * 65, "$(id)"):
            self.refused("start", *area, "--persistent", "x", "--volume-id", value)
        kit = ("--persistent", "x", "--volume-id", "abcd")
        self.refused("start", *area, *kit, "--simulate-free-mib", "1")
        # 管理画面の種類は、決めた2つだけ。起動するときにだけ選べる
        self.refused("start", *area, *kit, "--mode", "real")
        self.refused("stop", *area, "--mode", "gemma")
        self.refused("start", *area, *kit, "--mode", "gemma", "--simulate-chat", "x")
        self.refused("start", *area, *kit, "--rehearsal", "--simulate-chat", "x")

    def test_mistakes_are_explained_in_japanese(self) -> None:
        """打ち間違いの説明と、使い方の表示に、英語の決まり文句を混ぜない"""
        english = r"argument|invalid|required|expected|unrecognized|choice|usage|positional|options:|show this"
        area = ("--temporary", "x")
        for words, expected in (
            ((), "操作, --temporary がありません。"),
            (("strat", *area), "操作に「strat」はありません。"),
            (("status", *area, "--port"), "--port は使えません。"),
            (("status", *area, "--manager-port"), "--manager-port の後に、値を書いてください。"),
            (("status", *area, "--manager-port", "80"), "--manager-port：1024〜65535 の番号を指定してください。"),
            (("check", *area, "--simulate-free-mib", "abc"), "--simulate-free-mib には、数字を指定してください。"),
            (("switch", *area), "switch の後に、切り替える版の名前を書いてください。"),
            (("status", "0001-1", *area), "--release を使ってください。"),
        ):
            with self.subTest(words=words):
                shown = self.refused(*words)
                self.assertIn(expected, shown)
                self.assertNotRegex(shown, english)
        for command in (cli.main, rehearsal.main, prepare.main):
            shown = io.StringIO()
            with redirect_stdout(shown), self.assertRaises(SystemExit) as caught:
                command(["--help"])
            self.assertEqual(caught.exception.code, 0)
            self.assertIn("使い方： ", shown.getvalue())
            self.assertNotRegex(shown.getvalue(), english)

    def test_right_options(self) -> None:
        """場所は、いまいるフォルダーから数えた絶対パスに直す"""
        options = cli._parse(["switch", "0001-0.3.0", "--temporary", "x"])
        self.assertEqual((options.command, options.version), ("switch", "0001-0.3.0"))
        self.assertTrue(options.temporary.is_absolute())


class Commands(Restoring):
    def test_nothing_restored_yet(self) -> None:
        """復元する前に状態を見ても終了しても、フォルダーを作らない"""
        for command, expected in (("status", "まだありません"), ("stop", "起動しているものはありません"), ("url", "起動していません")):
            code, text = self.run_command(command)
            self.assertIn(expected, text)
            self.assertEqual(code, int(command == "url"))
            self.assertFalse(self.temporary.exists())
        code, text = self.run_command("switch", self.release)
        self.assertEqual(code, 1)
        self.assert_explained(text, "復元した環境がありません")
        self.assertFalse(self.temporary.exists())

    def test_switch_needs_to_know_the_source(self) -> None:
        """復元05：前回の起動の記録がなければ、版を切り替える前に、復元元の指定を求める"""
        with without_real_software() as called:
            self.assertEqual(self.run_command("start")[0], 0)
            self.assertEqual(self.run_command("switch", self.release, persistent=None)[0], 0)
            (self.temporary / "current.json").unlink()
            called.clear()
            code, text = self.run_command("switch", self.release, persistent=None)
            self.assertEqual((code, called), (1, []))
            self.assert_explained(text, "復元元の場所が分かりません", "--persistent")
            self.assertEqual(self.run_command("switch", self.release)[0], 0)

    def test_status_and_records(self) -> None:
        """復元01：状態と版が分かり、かかった時間が記録に残る"""
        with without_real_software():
            _, text = self.run_command("start")
        self.assertIn("使えるようになりました", text)
        code, text = self.run_command("status")
        self.assertEqual(code, 0)
        self.assertIn(self.release, text)
        self.assertIn("最後に起動できた版", text)
        [record] = self.area.logs.glob("restore-*.json")
        saved = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(saved["result"], "成功")
        self.assertEqual([s["name"] for s in saved["steps"]][:3], ["配布物の取り込み", "展開", "JupyterLabと日本語パックの導入"])
        self.assertIn("模擬", {f["result"] for f in saved["findings"]})

    def test_unexpected_failures_are_explained(self) -> None:
        """復元05：想定していない失敗でも、工程、影響、次の操作を日本語で示し、記録を残す"""
        full = OSError(errno.ENOSPC, "No space left on device")
        for error, expected in ((RuntimeError("試験用"), "想定していない問題"), (full, "空きがなくなりました")):
            with self.subTest(error=error), without_real_software(bring_up=error):
                code, text = self.run_command("start")
                self.assertEqual(code, 1)
                for part in ("中止しました。", f"失敗した工程  起動（版 {self.release}）", expected, "影響", "次の操作", str(error)):
                    self.assertIn(part, text)
                saved = json.loads(max(self.area.logs.glob("restore-*.json")).read_text(encoding="utf-8"))
                self.assertEqual(saved["result"], "失敗")
        with without_real_software():
            self.assertEqual(self.run_command("start")[0], 0)

    def test_simulated_values_are_marked(self) -> None:
        """復元01：予行演習では、マウントとGPUが模擬だと分かる"""
        _, text = self.run_command("check")
        self.assertRegex(text, r"模擬 +復元元の接続")
        self.assertRegex(text, r"模擬 +GPU +.*A40.*実物は確かめていない")
        with mock.patch.object(Machine, "mounted", lambda self, path: "fuse"):
            _, text = self.run_command("check", rehearsal=False)
        self.assertRegex(text, r"未確認 +GPU")

    def test_records_do_not_pile_up(self) -> None:
        """記録は、新しいものだけを残す"""
        logs = self.folder / "記録"
        logs.mkdir()
        for number in range(25):
            (logs / f"restore-20260101-{number:06d}.json").write_text("{}", encoding="utf-8")
        Report("start").save(logs, "成功")
        names = sorted(p.name for p in logs.iterdir())
        self.assertEqual(len(names), 20)
        self.assertNotIn("restore-20260101-000000.json", names)


class Japanese(Restoring):
    def test_default_language_and_font(self) -> None:
        """復元06：既定の表示言語とフォントの設定は、版のフォルダーの中にだけ書く"""
        runtime = Runtime(self.folder / "版 & 試験")
        runtime.japanese.mkdir(parents=True)
        configure(runtime)
        found = json.loads((runtime.lab_defaults / "overrides.json").read_text(encoding="utf-8"))
        self.assertEqual(found["@jupyterlab/translation-extension:plugin"], {"locale": "ja_JP"})
        conf = runtime.fonts_conf.read_text(encoding="utf-8")
        self.assertIn("版 &amp; 試験", conf)
        written = {p for p in self.folder.rglob("*") if p.is_file()} - {p for p in self.persistent.rglob("*") if p.is_file()}
        self.assertEqual(written, {runtime.lab_defaults / "overrides.json", runtime.fonts_conf})

    def test_common_characters(self) -> None:
        """復元06：フォントの確認に使う文字は、JIS X 0208 の6,879字"""
        found = common_characters()
        self.assertEqual(len(found), 6879)
        self.assertLessEqual(set(map(ord, "日本語あア、。〜−≒唾亜熙")), found)
        self.assertEqual(len(MENU), 8)
        with self.assertRaises(Exception):
            characters(b"\0" * 100)

    def test_font_in_a_folder_with_spaces(self) -> None:
        """復元06：空白を含む場所に復元しても、フォントの検索結果を読み取れる"""
        font = self.folder / "opt ai" / "日本語 フォント.otf"
        found = subprocess.CompletedProcess([], 0, stdout=f"Source Han Sans JP\n{font}", stderr="")
        with (
            mock.patch("restore.japanese.shutil.which", return_value="fc-match"),
            mock.patch("restore.japanese.subprocess.run", return_value=found),
            mock.patch("restore.japanese._glyphs", lambda path: {ord("日")} if path == font else set()),
        ):
            finding = _font_search()
        self.assertEqual((finding.result, finding.detail), (OK, "日本語には Source Han Sans JP が選ばれる"))

    def test_every_finding_must_pass(self) -> None:
        """復元06：復元したPythonでの確認に、不合格が1つでもあるか、終わらなければ、理由を伝えて止まる"""
        good = {"label": "文字コード", "result": "合格", "detail": "UTF-8"}
        bad = {"label": "日本語フォント", "result": "不合格", "detail": "3字が足りません"}
        for result, expected in (
            (subprocess.CompletedProcess([], 0, json.dumps([good]), ""), None),
            (subprocess.CompletedProcess([], 0, json.dumps([good, bad]), ""), "日本語フォント：3字が足りません"),
            (subprocess.CompletedProcess([], 1, "", "途中の記録"), "終了コード 1 で止まりました"),
            (subprocess.TimeoutExpired([], 300), "確認が終わりません"),
        ):
            with self.subTest(expected=expected), mock.patch("restore.japanese.subprocess.run", side_effect=[result]):
                if expected is None:
                    self.assertEqual([f.label for f in examine(self.area, Runtime(self.folder))], ["文字コード"])
                    continue
                with self.assertRaises(Problem) as caught:
                    examine(self.area, Runtime(self.folder))
                self.assertEqual(caught.exception.code, "JAPANESE_CHECK_FAILED")
                self.assertIn(expected, caught.exception.cause)

    def test_width(self) -> None:
        """全角と半角が混ざっても、表示の幅がそろう"""
        self.assertEqual(pad("合格", 6) + "|", "合格  |")
        self.assertEqual(pad("A合", 2) + "|", "A合|")


class Isolation(unittest.TestCase):
    """復元処理は、外部と通信せず、決めた相手とだけ話す。"""

    def imports(self, path: Path) -> set[str]:
        found = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                found.add(node.module)
        return found

    def test_only_the_standard_library(self) -> None:
        """復元01：標準ライブラリだけで動く。外部のアドレスを開く部品は使わない"""
        for path in RESTORE.glob("*.py"):
            with self.subTest(file=path.name):
                found = self.imports(path)
                outside = {n for n in found if n.split(".")[0] not in sys.stdlib_module_names}
                outside -= {"restore.cli", "restore.release"}
                # モデルの準備は、頼まれたときにだけ、別の処理として動かす
                outside -= {"model_setup.cli"} if path.name == "__main__.py" else set()
                # 復元したPythonの中でだけ使う、JupyterLabの部品
                self.assertLessEqual(outside, {"jupyterlab_server.translation_utils"} if path.name == "japanese.py" else set())
                self.assertFalse(found & {"urllib.request", "ftplib", "smtplib", "ssl", "xmlrpc.client", "webbrowser"})
                self.assertEqual("http.client" in found, path.name == "services.py")

    def test_no_shell_and_no_addresses(self) -> None:
        """復元07：シェルを通した実行はなく、外部のアドレスも、課金や実機操作の呼び出しも含まない"""
        for path in [*RESTORE.glob("*.py"), RESTORE / "restore.sh"]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertNotIn("shell=True", text)
                self.assertNotRegex(text, r"https?://(?!\{HOST\})")
                self.assertNotRegex(text, r"runpodctl|graphql|api\.runpod|\bcurl\b|\bwget\b")

    def test_real_paths_are_not_fixed(self) -> None:
        """復元04：実機の場所を決め打ちしない"""
        for path in [*RESTORE.glob("*.py"), RESTORE / "restore.sh"]:
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"/workspace|/opt/ai", path.name)


class Output(unittest.TestCase):
    def test_other_encodings_do_not_stop_it(self) -> None:
        """日本語を表せない出力先でも、途中で止まらない"""
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="ascii")
        with redirect_stdout(stream):
            self.assertEqual(cli.main(["status", "--temporary", str(Path(__file__).parent / "ない場所")]), 0)
            stream.flush()
        self.assertIn(b"?", raw.getvalue())
