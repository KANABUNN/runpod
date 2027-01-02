"""復元処理のコマンド。画面への表示は、すべて日本語にする。"""

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, NoReturn

from . import japanese, problems, settings
from .area import Area, Version
from .build import Builder
from .kit import DEMO, MODE_LABELS, RELEASE_NAME, VOLUME_ID, Kit
from .machine import Machine
from .preflight import Plan, Preflight
from .problems import Problem
from .report import OK, Report, explain, pad
from .services import Choice, Service, Services

MIN_PYTHON = (3, 12)
_PREPARE = "手元のPCで復元用の一式を準備して、ボリュームへ入れてください。"
_PREPARE_REHEARSAL = "{me} prepare を実行して、復元用の一式を準備してください。"
# 予行演習では、場所と番号の指定のしかたが違う
_REHEARSAL_WORDS = {
    "--persistent": "--folder",
    "--temporary": "--folder",
    "--volume-id": "rehearsal.json の volume_id",
}


def _match(pattern, message: str) -> Callable[[str], str]:
    def check(value: str) -> str:
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError(message)
        return value

    return check


def port_number(value: str) -> int:
    if not value.isdecimal() or not 1024 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("1024〜65535 の番号を指定してください。")
    return int(value)


def place(value: str) -> Path:
    if not value.strip():
        raise argparse.ArgumentTypeError("フォルダーを指定してください。")
    return Path(os.path.abspath(value))


def fit(text: str, me: str, *, rehearsal: bool) -> str:
    """案内の言葉を、利用者がいま使っている呼び出し方（`me`）に合わせる。"""
    if rehearsal:
        for name, word in _REHEARSAL_WORDS.items():
            text = text.replace(name, word)
    return text.replace("{prepare}", _PREPARE_REHEARSAL if rehearsal else _PREPARE).replace("{me}", me)


# argparse が英語で出す説明と、その日本語。ここにない説明は、そのまま出す
_MISTAKES = (
    (r"the following arguments are required: (.+)", r"\1 がありません。"),
    (r"unrecognized arguments: (.+)", r"\1 は使えません。"),
    (r"argument (.+?): invalid choice: '(.*?)'.*", r"\1に「\2」はありません。"),
    (r"argument (.+?): expected one argument", r"\1 の後に、値を書いてください。"),
    (r"argument (.+?): invalid int value: .+", r"\1 には、数字を指定してください。"),
    (r"argument (.+?): (.+)", r"\1：\2"),
)


class Parser(argparse.ArgumentParser):
    """説明を日本語で出す、引数の読み取り。"""

    def __init__(self, **options: Any) -> None:
        super().__init__(
            formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False, add_help=False, **options
        )
        self._positionals.title, self._optionals.title = "操作", "項目"
        self.add_argument("-h", "--help", action="help", help="この説明を表示する")

    def format_help(self) -> str:
        return super().format_help().replace("usage: ", "使い方： ", 1)

    def error(self, message: str) -> NoReturn:
        for pattern, japanese_text in _MISTAKES:
            if found := re.fullmatch(pattern, message, re.DOTALL):
                message = found.expand(japanese_text)
                break
        self.exit(2, f"指定が正しくありません。{message}\n使い方は --help で確かめられます。\n")


class Session:
    """1回の実行。"""

    def __init__(self, options: argparse.Namespace) -> None:
        self._options = options
        free = options.simulate_free_mib
        self._machine = Machine(None if free is None else free * 1024 * 1024)
        self._area = Area(options.temporary)
        # 指定がなければ、前回の起動で使った場所
        persistent = options.persistent or self._area.current.get("persistent")
        self._kit = Kit(Path(persistent)) if persistent else None
        self._services = Services(self._area, self._machine)
        self._report = Report(options.command)
        # 一時領域を使い始めるまでは、記録も書かない
        self._writable = False

    def run(self) -> int:
        try:
            code = getattr(self, f"_{self._options.command.replace('-', '_')}")()
        except Problem as problem:
            self._explain(problem)
            return 1
        except KeyboardInterrupt:
            self._interrupted()
            return 130
        except Exception as error:
            stage = self._report.stage
            full = isinstance(error, OSError) and problems.is_disk_full(error)
            self._explain(problems.disk_full(stage, self._area.root, error) if full else problems.unexpected(stage, error))
            return 1
        return code

    # --- 操作 ---------------------------------------------------------

    def _check(self) -> int:
        """点検だけをする。永続領域と一時領域には書き込まない。"""
        self._report.heading("復元できるかを点検します（永続領域と一時領域には、何も書き込みません）")
        self._preflight(deep=True)
        self._ports()
        print("\n復元できます。")
        return 0

    def _start(self) -> int:
        self._report.heading("復元前の点検")
        plan = self._preflight()
        ports = self._ports()
        with self._area.locked():
            self._writable = True
            version = plan.ready or self._build(plan)
            assert self._kit
            if number := settings.load(self._kit, self._area):
                self._report.heading(f"JupyterLabの設定を、控え {number} から戻しました")
            self._launch(version, ports)
            self._finish()
        return 0

    def _switch(self) -> int:
        """復元済みの別の版に切り替える。復元元の一式は読まない。"""
        name = self._options.version
        with self._ours():
            self._writable = True
            version = self._area.version(name)
            others = [v.name for v in self._area.versions()]
            if version is None or version.damage():
                raise problems.version_unusable(name, [other for other in others if other != name])
            if self._options.mode not in version.modes:
                raise problems.mode_not_available(name, MODE_LABELS[self._options.mode])
            if self._kit is None:
                raise problems.source_not_given()
            self._launch(version, self._ports())
            self._finish()
        return 0

    def _stop(self) -> int:
        if not self._area.inspect():
            print("起動しているものはありません。")
            return 0
        with self._area.locked():
            running = [service.label for service in self._services.all if service.running]
            if left := self._services.stop_all():
                raise problems.stop_failed(left)
        print(f"終了しました：{'、'.join(running)}" if running else "起動しているものはありません。")
        return 0

    def _status(self) -> int:
        if not self._area.inspect():
            print(f"一時領域 {self._area.root} に、復元した環境はまだありません。")
            return 0
        for service in self._services.all:
            print(f"{pad(service.label, 14)}{self._state(service)}")
        current = self._area.current
        for version in self._area.versions():
            size, time = version.record.get("bytes", 0), str(version.record.get("restored_at", ""))[:16].replace("T", " ")
            mark = "（最後に起動できた版）" if version.name == current.get("release") else ""
            print(f"{pad('復元済みの版', 14)}{version.name}  {problems.size(size)}  {time} に復元{mark}")
        return 0

    def _url(self) -> int:
        """JupyterLabを開くためのアドレス。合言葉を含むため、頼まれたときだけ表示する。"""
        lab = self._services.lab
        running = lab.running
        if not running:
            print("JupyterLabは起動していません。")
            return 1
        print(f"{lab.url(running['port'])}?token={lab.token}")
        return 0

    def _save_settings(self) -> int:
        """JupyterLabの設定を、永続領域に控える。"""
        assert self._kit
        self._report.heading("保存先の点検")
        self._checker().source(self._options.volume_id)
        with self._ours():
            number, count = settings.save(self._kit, self._area)
        if number:
            print(f"\nJupyterLabの設定（{count}件）を、控え {number} として永続領域に保存しました。")
        else:
            print("\n前の控えから変わっていないため、保存していません。")
        print("控えるのは設定だけです。作業フォルダーのノートやテキストは、「ダウンロード」で手元に保存してください。")
        return 0

    # --- 共通の部分 ----------------------------------------------------

    def _checker(self) -> Preflight:
        assert self._kit
        return Preflight(self._kit, self._area, self._machine, self._report, rehearsal=self._options.rehearsal)

    def _preflight(self, *, deep: bool = False) -> Plan:
        options = self._options
        return self._checker().run(options.volume_id, options.release, mode=options.mode, deep=deep)

    def _ours(self):
        """すでに使っている一時領域だけを開く。なければ作らずに止まる。"""
        if not self._area.inspect():
            raise problems.nothing_restored(self._area.root)
        return self._area.locked()

    def _ports(self) -> dict[Service, int]:
        """使うポートを決め、ほかのソフトが使っていないことを確かめる。"""
        services = self._services
        wanted = {services.manager: self._options.manager_port, services.lab: self._options.jupyter_port}
        ports = {service: services.port(service, port) for service, port in wanted.items()}
        services.check_ports(ports)
        self._report.found("ポート", OK, "、".join(f"{service.label} {port}" for service, port in ports.items()))
        return ports

    def _build(self, plan: Plan) -> Version:
        self._report.heading("復元")
        self._services.vacate(plan.release.name)
        version = Builder(self._area, plan.release, plan.manifest, plan.target, self._report).build()
        self._report.facts["restored_bytes"] = version.record["bytes"]
        return version

    def _launch(self, version: Version, ports: dict[Service, int]) -> None:
        self._report.heading(f"起動（版 {version.name}）")
        japanese.make_notebooks(self._area)
        assert self._kit
        choice = Choice(
            # 配色の選択は、Podを停止しても残るように永続領域へ置く
            settings=self._kit.settings / "manager",
            mode=self._options.mode,
            models=self._kit.models,
            simulated=self._options.simulate_chat,
        )
        self._services.bring_up(version, ports, choice, self._started)
        self._area.set_current(version.name, str(self._kit.root))
        self._area.tidy()

    def _started(self, service: Service, port: int, detail: str, fresh: bool) -> None:
        self._report.found(service.label, "起動" if fresh else "起動済み", f"{service.url(port)}  {detail}")

    def _finish(self) -> None:
        seconds = self._report.seconds
        self._report.save(self._area.logs, "成功")
        print(f"\n使えるようになりました（{seconds:.1f}秒）。どちらも、このPC（コンテナー）の中からだけ開けます。")
        if self._options.mode != DEMO:
            print("会話AIは、管理画面の「会話・画像認識」から起動します。この操作では起動しません。")
            print("AIを終了しても、Podの料金は続きます。利用後は、RunpodでPodを停止してください。")
        print(f"この後の操作は、{self._options.command} の代わりに次の言葉を付けて実行します。")
        if self._options.called_as:
            print("  open    画面をChromeで開く")
        else:
            print("  url     JupyterLabを開くアドレスを表示する")
        print("  status  状態を見る")
        print("  stop    終了する。作業フォルダーのファイルは残る")

    def _state(self, service: Service) -> str:
        running = service.running
        if not running:
            return "停止中"
        answer = "" if service.answers(running["port"]) else "（応答がありません）"
        about = f"  {conditions}" if (conditions := service.conditions()) else ""
        return f"起動中{answer}  {service.url(running['port'])}  版 {running['release']}{about}"

    # --- 失敗の案内 ----------------------------------------------------

    @property
    def _me(self) -> str:
        """利用者がそのまま実行できる、このコマンドの呼び出し方。"""
        if self._options.called_as:
            return self._options.called_as
        options = self._options
        given = (("--persistent", options.persistent), ("--temporary", options.temporary), ("--volume-id", options.volume_id))
        entry = f"sh {quoted(options.entry)}" if options.entry else "restore.pyz"
        return " ".join([entry, *(f"{name} {quoted(str(value))}" for name, value in given if value)])

    def _effects(self, problem: Problem) -> list[str]:
        """影響を受けた範囲。決まり文句ではなく、いまの状態を調べて伝える。"""
        lines = [problem.effect] if problem.effect else []
        if problem.stage != problems.SETTINGS:
            lines.append("永続領域（復元用の一式、設定、モデル）には、何も書き込んでいません。")
        else:
            lines.append("永続領域にある前の控えは、そのまま残っています。")
        running = [s for s in self._services.all if s.running]
        for service in running:
            lines.append(f"{service.label}は、{self._state(service)} のままです。")
        if not running:
            lines.append("管理画面とJupyterLabは、どちらも起動していません。")
        if not self._writable and self._options.command in ("check", "start"):
            lines.append("一時領域への書き込みは、始めていません。")
        return lines

    def _remedies(self, problem: Problem) -> list[str]:
        """次の操作。使える別の版があれば、その使い方も加える。"""
        lines = list(problem.next)
        if self._options.command != "start" or problem.stage in (problems.SOURCE, problems.AREA, problems.PORT):
            return lines
        running = any(service.running for service in self._services.all)
        current = self._area.version(str(self._area.current.get("release")))
        if current and not running:
            lines.append(f"急ぐときは、復元済みの版 {current.name} をすぐに起動できます。{{me}} switch {current.name}")
        elif not running and (older := self._older_release()):
            lines.append(f"急ぐときは、前の版から復元できます。{{me}} start --release {older}")
        return lines

    def _older_release(self) -> str | None:
        """復元元にある、失敗した版の次に新しい版。"""
        try:
            names = [release.name for release in self._kit.releases() if release.checksums] if self._kit else []
        except Problem:
            return None
        failed = self._options.release or (names[0] if names else "")
        return next((name for name in names if name < failed), None)

    def _explain(self, problem: Problem) -> None:
        effects = self._effects(problem)
        rehearsal = bool(self._options.called_as)
        remedies = [fit(line, self._me, rehearsal=rehearsal) for line in self._remedies(problem)]
        explain(problem, effects, remedies)
        if self._writable:
            detail = {name: value for name, value in asdict(problem).items() if name != "next"}
            self._report.save(self._area.logs, "失敗", problem=detail | {"next": remedies, "effects": effects})
            print(f"  {pad('記録', 14)}{self._area.logs}")
        sys.stdout.flush()

    def _interrupted(self) -> None:
        print("\n中断しました。途中のものは使われません。次に実行したときに片付けて、やり直します。")
        for line in self._effects(Problem("INTERRUPTED", self._options.command, "", ())):
            print(f"  {line}")
        if self._writable:
            self._report.save(self._area.logs, "中断")


def quoted(value: str) -> str:
    return f'"{value}"' if set(value) & set(" 　()&;'") else value


_COMMANDS = {
    "check": "復元できるかを点検する。永続領域と一時領域には、何も書き込まない",
    "start": "点検し、足りないものだけを復元して、管理画面とJupyterLabを起動する",
    "switch": "復元済みの別の版に切り替える（例：switch 0001-0.3.1）",
    "status": "起動の状態と、復元済みの版を表示する",
    "url": "JupyterLabを開くための、合言葉の付いたアドレスを表示する",
    "stop": "管理画面とJupyterLabを終了する。会話AIも終わる。作業フォルダーのファイルは残る",
    "save-settings": "JupyterLabの設定だけを、永続領域に控える。ノートやテキストは控えない",
}
# 永続領域がなければできない操作
NEEDS_KIT = ("check", "start", "save-settings")
# 管理画面の種類を選べる操作
TAKES_MODE = ("check", "start", "switch")


def _parser() -> Parser:
    parser = Parser(
        prog="restore",
        description="日本語環境と統合管理画面を、永続領域の一式から復元して起動する。",
        epilog="\n".join(f"  {pad(name, 16)}{text}" for name, text in _COMMANDS.items())
        + "\n\n会話AIのモデルの準備（model）と、新しい版を永続領域に加える操作（release）は、別の処理で行う。"
        "\n使い方は、model --help と release --help で表示する。",
    )
    add = parser.add_argument
    add("command", choices=_COMMANDS, metavar="操作", help="下の一覧から1つ")
    add("version", nargs="?", type=_match(RELEASE_NAME, "版の名前ではありません。"), metavar="版", help="switch で使う版")
    add("--persistent", type=place, metavar="フォルダー", help="永続領域のマウント先。中に setup と models がある")
    add("--temporary", type=place, required=True, metavar="フォルダー", help="一時領域。実行環境を作る場所")
    add("--volume-id", type=_match(VOLUME_ID, "識別番号の形ではありません。"), metavar="番号", help="保存先の識別番号")
    add("--release", type=_match(RELEASE_NAME, "版の名前ではありません。"), metavar="版", help="使う版（初期値はいちばん新しい版）")
    add("--mode", choices=MODE_LABELS, metavar="種類", help="管理画面の種類。demo はデモ（初期値）、gemma は実モデル用。どちらも、AIは起動しない")
    add("--manager-port", type=port_number, metavar="番号", help="管理画面のポート（初期値 8790）")
    add("--jupyter-port", type=port_number, metavar="番号", help="JupyterLabのポート（初期値 8890）")
    add("--rehearsal", action="store_true", help="予行演習。普通のフォルダーをボリュームの代わりに使う")
    add("--simulate-free-mib", type=int, metavar="MiB", help="予行演習で、空き容量をこの値に見せかける")
    add("--simulate-chat", type=place, metavar="フォルダー", help="予行演習で、代わりの推論サーバーの用意がある場所")
    # 案内に表示する、このコマンドの呼び出し方。restore.sh と予行演習が付ける
    add("--called-as", default="", help=argparse.SUPPRESS)
    add("--entry", default="", help=argparse.SUPPRESS)
    return parser


def _parse(arguments: Sequence[str]) -> argparse.Namespace:
    parser = _parser()
    options = parser.parse_args(arguments)
    if options.command in NEEDS_KIT and not (options.persistent and options.volume_id):
        parser.error(f"{options.command} には、--persistent と --volume-id が必要です。")
    if options.command == "switch" and not options.version:
        parser.error("switch の後に、切り替える版の名前を書いてください。復元済みの版は、status で確かめられます。")
    if options.command != "switch" and options.version:
        parser.error("版の名前だけを書けるのは、switch のときです。ほかの操作では --release を使ってください。")
    for name in ("simulate_free_mib", "simulate_chat"):
        if getattr(options, name) is not None and not options.rehearsal:
            parser.error(f"--{name.replace('_', '-')} は、--rehearsal と一緒に使ってください。")
    if options.mode and options.command not in TAKES_MODE:
        parser.error(f"--mode を付けられるのは、{'、'.join(TAKES_MODE)} のときです。")
    options.mode = options.mode or DEMO
    if options.simulate_chat and options.mode == DEMO:
        parser.error("--simulate-chat は、--mode gemma と一緒に使ってください。")
    return options


def main(arguments: Sequence[str]) -> int:
    # 出力先が日本語を表せない文字コードでも、途中で止まらないようにする
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if arguments[:1] == ["probe"]:
        findings = japanese.probe(Path(arguments[1]), Path(arguments[2]))
        print(json.dumps([asdict(finding) for finding in findings]))
        return 0
    return Session(_parse(arguments)).run()
