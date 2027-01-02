"""モデルの準備のコマンド。画面への表示は、すべて日本語にする。

    sh <永続領域>/setup/restore.sh model [check|fetch|verify] --persistent … --temporary … --volume-id …
"""

import argparse
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import model_lock
from model_lock import Bundle, Gap, Lock
from restore.area import Area, try_lock
from restore.cli import Parser, fit, place, quoted
from restore.kit import VOLUME_ID, Kit
from restore.machine import Machine
from restore.preflight import Preflight
from restore.problems import Problem, unexpected
from restore.report import NOTE, OK, Report, explain, pad

from . import place as placing
from . import problems
from .source import Opener, Source, open_url

_COMMANDS = {
    "check": "準備の状態と、配布元にあるものを点検する。何も書き込まず、ファイルも取得しない（初期値）",
    "fetch": "足りないものだけを取得して永続領域に置き、全部を読み直して確かめる",
    "verify": "置いてあるものを全部読み、固定表と同じかを確かめる。何も書き込まない",
}
_PARTS = {"server": "推論サーバー", "model": "会話AIのモデル"}
_IDS = {label: id for id, label in _PARTS.items()}
# 記録はあるのに、いまのファイルと合わない
_BROKEN = {
    "different": "記録の内容が、固定表と違う",
    "missing": "{name} がない",
    "size": "{name} の大きさが {found:,} バイトで、正しくは {wanted:,} バイト",
}


class Session:
    """1回の実行。"""

    def __init__(self, options: argparse.Namespace, lock: Lock, opener: Opener) -> None:
        self._options = options
        self._lock = lock
        self._kit = Kit(options.persistent)
        self._area = Area(options.temporary)
        self._machine = Machine()
        self._source = Source(lock, opener)
        self._report = Report(f"model {options.command}")
        bundles = {"server": lock.server, "model": lock.model}
        self._bundles = {_PARTS[id]: bundles[id] for id in _PARTS if options.only in (None, id)}
        # 指定された保存先そのものだと、確かめ終えたか
        self._identified = False
        # この実行で、中身を全部読んで固定表と同じだと確かめたものと、照合（verify）で違うと分かったもの
        self._matched: set[str] = set()
        self._differing = ""

    def run(self) -> int:
        try:
            getattr(self, f"_{self._options.command}")()
        except Problem as problem:
            self._explain(problem)
            return 1
        except KeyboardInterrupt:
            self._interrupted()
            return 130
        except Exception as error:
            self._explain(unexpected(self._report.stage, error))
            return 1
        return 0

    # --- 操作 ---------------------------------------------------------

    def _check(self) -> None:
        """点検だけをする。永続領域にも一時領域にも書き込まず、モデルも受け取らない。"""
        self._table()
        if not (waiting := self._look(repair=False)):
            print("\n準備は終わっています。取得するものはありません。")
            return
        if self._options.offline:
            self._report.found("配布元との照合", NOTE, "--offline のため、確かめていない")
        else:
            self._confirm(waiting)
        needed = self._space(waiting)
        print(f"\n準備は、まだ終わっていません。取得するのは、{'と'.join(waiting)}の {problems.amount(needed)} です。")
        print(f"取得するには、次を実行します。\n  {self._guide('{fetch}')}")

    def _fetch(self) -> None:
        options = self._options
        waiting = self._look(repair=options.repair)
        if not waiting:
            print("\n準備は終わっています。取得するものはありません。")
            return
        self._confirm(waiting)
        self._space(waiting)
        with self._alone():
            total = placing.Taken()
            for label, bundle in waiting.items():
                self._report.heading(f"{label}（{bundle.repo_id}）")
                total += placing.fetch(bundle, self._kit.models, self._source, self._say)
                self._matched.add(label)
        print("\n準備が終わりました。永続領域にあるので、Podを起動し直しても、取得し直す必要はありません。")
        for name, count, seconds in (
            ("取得", total.received_bytes, total.received_seconds),
            ("読み直し", total.read_bytes, total.read_seconds),
        ):
            print(f"  {pad(name, 10)}{problems.amount(count)}　{placing.speed(count, seconds)}")
        print("  GPUへの読み込みにかかる時間は、管理画面で会話AIを起動したときに表示されます。")

    def _verify(self) -> None:
        """全部を読み直す。読み取りだけで、記録も書き換えない。"""
        if waiting := self._look(repair=False):
            raise problems.nothing_to_verify("と".join(waiting))
        self._report.heading("読み直しての照合（何も書き込みません）")
        total = placing.Taken()
        for label, bundle in self._bundles.items():
            for file in bundle.files:
                different, taken = placing.difference(bundle.folder(self._kit.models) / file.name, file, self._say)
                if different:
                    self._differing = label
                    raise problems.read_differs(file.name, different)
                total += taken
                self._say(f"  {file.name}　固定表と一致しました（{placing.speed(taken.read_bytes, taken.read_seconds)}）。")
            self._matched.add(label)
        seconds = placing.speed(total.read_bytes, total.read_seconds)
        print(f"\nすべて、固定表と一致しました。読んだ量は {problems.amount(total.read_bytes)}、{seconds}です。")

    # --- 点検 ---------------------------------------------------------

    def _table(self) -> None:
        """この版で使うもの。配布元へ尋ねる前から、決まっている。"""
        self._report.heading("固定表（この版で使うもの。コマンドの指定では変えられません）")
        about = {
            _PARTS["server"]: f"{self._lock.server_version}（{self._lock.server_build}）、コミット {self._lock.server.revision}",
            _PARTS["model"]: f"リビジョン {self._lock.model.revision}",
        }
        for label, bundle in self._bundles.items():
            self._say(f"  {label}　{bundle.repo_id}　{about[label]}")
            for file in bundle.files:
                self._say(f"    {file.name}　{file.bytes:,} バイト\n      SHA-256　{file.sha256}")

    def _look(self, *, repair: bool) -> dict[str, Bundle]:
        """保存先を確かめ、置いてあるものを調べる。これから取得するか、確かめ直すものを返す。"""
        self._report.heading("保存先の点検")
        preflight = Preflight(self._kit, self._area, self._machine, self._report, rehearsal=self._options.rehearsal)
        preflight.source(self._options.volume_id)
        self._identified = True
        if _PARTS["server"] in self._bundles:
            self._library()
        waiting = {}
        for label, bundle in self._bundles.items():
            gap = model_lock.inspect(bundle, self._kit.models)
            if gap is None:
                self._report.found(label, OK, f"確かめ終えたものがある。{problems.amount(bundle.bytes)}")
            elif gap.kind == "unreadable":
                raise problems.no_models_folder(bundle.folder(self._kit.models))
            elif gap.kind in _BROKEN:
                if not repair:
                    raise problems.record_disagrees(label, bundle.folder(self._kit.models), _describe(gap))
                self._report.found(label, NOTE, f"記録と合わないため、確かめ直す（{_describe(gap)}）")
            else:
                self._report.found(label, NOTE, self._unfinished(bundle, gap))
            if gap or repair:
                waiting[label] = bundle
        return waiting

    def _library(self) -> None:
        """このPodで推論サーバーが動きそうかの目安。大きなモデルを取得する前に知らせる。止めはしない。"""
        found, built = self._machine.glibc, self._lock.server_glibc
        if found is None:  # 手元のWindowsでの予行演習
            return
        here, there = (".".join(map(str, version)) for version in (found, built))
        about = f"glibc {here}。推論サーバーの配布物は、{there} の環境で作られている"
        if found >= built:
            self._report.found("基本ライブラリ", OK, about)
        else:
            self._report.found("基本ライブラリ", NOTE, f"{about}ため、ここでは動かないことがある。--only server で先に取得して、動くかを確かめる")

    def _unfinished(self, bundle: Bundle, gap: Gap) -> str:
        if gap.kind == "absent":
            return f"まだ取得していない。{problems.amount(bundle.bytes)}"
        # 別の端末で取得している最中のこともあるので、「止まっている」とは言わない
        return f"まだ確かめ終えていない。残りの見込みは {problems.amount(placing.left(bundle, self._kit.models))}"

    def _confirm(self, waiting: dict[str, Bundle]) -> None:
        for label, bundle in waiting.items():
            self._source.confirm(bundle)
            host = self._source.host(bundle)
            self._report.found("配布元との照合", OK, f"{label}：{host} にある名前、バイト数、SHA-256が、固定表と一致")

    def _space(self, waiting: dict[str, Bundle]) -> int:
        """保存先の空き。返すのは、これから書く量。"""
        needed = sum(placing.left(bundle, self._kit.models) for bundle in waiting.values())
        free = self._machine.free_bytes(self._kit.models)
        if free >= needed:
            self._report.found("保存先の空き", OK, f"{problems.amount(free)}。これから書くのは {problems.amount(needed)}")
        elif self._options.skip_space_check:
            self._report.found("保存先の空き", NOTE, f"{problems.amount(free)} と表示される。指定により、そのまま続ける")
        else:
            raise problems.not_enough_space(self._kit.models, needed, free)
        return needed

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """このPodで、モデルの準備が同時に2つ動かないようにする。復元や起動は、妨げない。"""
        with self._area.locked():
            file = (self._area.run / "model.lock").open("a+b")
        with file:
            if not try_lock(file):
                raise problems.busy(self._area.run / "model.lock")
            yield

    # --- 表示 ---------------------------------------------------------

    def _say(self, text: str) -> None:
        print(text, flush=True)

    @property
    def _commands(self) -> dict[str, str]:
        """案内に出す操作。どれにも、最初に指定された対象を付けて、取得する範囲が広がらないようにする。

        照合が合わなかったときは、合わなかった対象だけに絞る。`{confirm}` だけは絞らず、最初の範囲を全部照合する。

        配布元へ尋ねない（--offline）、確かめ直す（--repair）という頼み方は、同じ操作をやり直すときにも続ける。
        外すと、別の操作になる。容量の点検を省くこと（--skip-space-check）は続けず、そのたびに選んでもらう。
        """
        options = self._options
        given = f" --only {options.only}" if options.only else ""
        only = f" --only {_IDS[self._differing]}" if self._differing else given
        return {
            "check": f"check{only}{' --offline' if options.offline else ''}",
            "fetch": f"fetch{only}{' --repair' if options.repair else ''}",
            "repair": f"fetch{only} --repair",
            "verify": f"verify{only}",
            "confirm": f"verify{given}",
        }

    def _guide(self, text: str) -> str:
        """案内の `{fetch}` などを、利用者がそのまま実行できるコマンドに置き換える。"""
        for name, command in self._commands.items():
            text = text.replace(f"{{{name}}}", f"{{me}} {command}")
        return fit(text, self._me, rehearsal=bool(self._options.called_as))

    @property
    def _me(self) -> str:
        """このコマンドの呼び出し方。対象は入っていないので、案内には `_guide` を使う。"""
        options = self._options
        if options.called_as:
            return options.called_as
        entry = f"sh {quoted(options.entry)}" if options.entry else "restore.pyz"
        places = (("--persistent", options.persistent), ("--temporary", options.temporary), ("--volume-id", options.volume_id))
        return " ".join([entry, "model", *(f"{name} {quoted(str(value))}" for name, value in places)])

    def _effects(self) -> list[str]:
        """影響を受けた範囲。決まり文句ではなく、いまの状態を調べて伝える。"""
        if not self._identified:
            return ["永続領域には、何も書き込んでいません。"]
        lines = [f"{label}は、{self._state(label, bundle)}。" for label, bundle in self._bundles.items()]
        return [*lines, "復元用の一式、設定、動いている管理画面とJupyterLabには、影響しません。"]

    def _state(self, label: str, bundle: Bundle) -> str:
        """いま、起動に使えるか。

        `inspect` が見るのは、記録と大きさだけ。同じ大きさのまま中身が変わっても、「使える」という答えになる。
        そこで、中身を読み直す操作（verify と --repair）では、読み直した結果がそろうまで「使える」とは言わない。
        """
        if label == self._differing:
            return "中身が固定表と一致していません。一致を確かめるまで、起動には使わないでください"
        if model_lock.inspect(bundle, self._kit.models):
            return "まだ使えません。確かめ終えるまで、起動には使われません"
        if (self._options.command == "verify" or self._options.repair) and label not in self._matched:
            return "まだ読み直し終えていないため、固定表と一致するか分かりません"
        return "使える状態のままです"

    def _explain(self, problem: Problem) -> None:
        explain(problem, self._effects(), [self._guide(line) for line in problem.next])
        sys.stdout.flush()

    def _interrupted(self) -> None:
        command = self._options.command
        if command == "fetch":
            about = "続けるときは、次を実行します。受け取ったところまでは、確かめてから使います。"
        else:
            about = "やり直すときは、次を実行します。"
        print(f"\n中断しました。{about}\n  {self._guide(f'{{{command}}}')}")
        for line in self._effects():
            print(f"  {line}")


def _describe(gap: Gap) -> str:
    return _BROKEN[gap.kind].format(name=gap.name, found=gap.found or 0, wanted=gap.wanted or 0)


def _parse(arguments: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog="restore model",
        description="会話AIのモデルと推論サーバーを、永続領域に準備する。頼まれたときだけ、決めた版を取得する。",
        epilog="\n".join(f"  {pad(name, 16)}{text}" for name, text in _COMMANDS.items())
        + "\n\n2つのPodから同時に実行しないでください。永続領域では、ほかのPodの書き込みを検知できません。",
    )
    add = parser.add_argument
    add("command", nargs="?", choices=_COMMANDS, default="check", metavar="操作", help="下の一覧から1つ")
    add("--persistent", type=place, required=True, metavar="フォルダー", help="永続領域のマウント先。この中の models に置く")
    add("--temporary", type=place, required=True, metavar="フォルダー", help="一時領域。同時に2つ動かないようにする目印だけを置く")
    add("--volume-id", required=True, type=_volume_id, metavar="番号", help="保存先の識別番号")
    add("--only", choices=_PARTS, metavar="種類", help="server は推論サーバーだけ、model はモデルだけ（初期値は両方）")
    add("--offline", action="store_true", help="check で、配布元へ尋ねずに、置いてあるものだけを点検する")
    add("--repair", action="store_true", help="fetch で、確かめ終えたものも読み直し、固定表と違うものも取得し直す")
    add("--skip-space-check", action="store_true", help="fetch で、空き容量が足りないと表示されても続ける")
    add("--rehearsal", action="store_true", help="予行演習。普通のフォルダーをボリュームの代わりに使う")
    add("--called-as", default="", help=argparse.SUPPRESS)
    add("--entry", default="", help=argparse.SUPPRESS)
    options = parser.parse_args(arguments)
    for name, command in (("offline", "check"), ("repair", "fetch"), ("skip_space_check", "fetch")):
        if getattr(options, name) and options.command != command:
            parser.error(f"--{name.replace('_', '-')} を付けられるのは、{command} のときです。")
    return options


def _volume_id(value: str) -> str:
    if not VOLUME_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("識別番号の形ではありません。")
    return value


def main(arguments: Sequence[str], lock: Lock | None = None, opener: Opener = open_url) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    return Session(_parse(arguments), lock or model_lock.load(), opener).run()
