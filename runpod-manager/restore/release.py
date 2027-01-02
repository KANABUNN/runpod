"""PCから送った新しい版を、永続領域に加える。

    sh <送った一式>/setup/releases/<版>/restore.sh release [check|add] --persistent … --temporary … --volume-id …

照合表（checksums.txt）のない版は、どの復元処理も選ばない。そこで、残りをすべて書き、置いた先から読み直して
確かめてから、照合表を最後に置く。どこで止まっても、それまで使っていた版が使われ続ける。

書くのは、新しく作る版のフォルダーの中だけ。前からある版、入口、手引き、設定、モデルには触れない。同じ名前の
フォルダーがあれば、中身にかかわらず、書く前に止まる。途中で止まったときも、書いたものを消したり、続きから
書き足したりはしない。

永続領域では、書いたものの反映が遅れることがある。読み直しは、決めた回数だけ待ってやり直し、それでも確かめ
られなければ止まる。別のPodから見たときに、書いた順に現れることまでは、保証できない。
"""

import argparse
import hashlib
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from . import problems as common
from . import release_problems as problems
from . import store
from .area import Area
from .cli import Parser, fit, place, quoted
from .kit import CHECKSUMS, RELEASE_NAME, RELEASES, VOLUME_ID, Kit, Release
from .kit import read_checksums, read_small, write_checksums
from .machine import Machine
from .preflight import Preflight
from .problems import Problem, original, size
from .report import NOTE, OK, Report, explain, pad

_COMMANDS = {
    "check": "送った版と、加える先を点検する。すでに加えてあれば、送った版と同じかを照合する。"
    "何も書き込まない（初期値）",
    "add": "点検してから、新しいフォルダーに書き、読み直して確かめ、照合表を最後に置く",
}
# 読み直して違ったときに、反映を待つ秒数。公式の説明では、一覧は1分ほど前のものが返ることがある
_WAITS = (5, 10, 20, 30, 60)
_ENTRY = "restore.sh"
_SHA256 = re.compile(r"[0-9a-f]{64}")


class Session:
    """1回の実行。"""

    def __init__(self, options: argparse.Namespace) -> None:
        self._options = options
        self._kit = Kit(options.persistent)
        self._machine = Machine()
        self._report = Report(f"release {options.command}")
        self._source: Path = options.source
        # 加える版。名前、置く場所、照合表の中身。送った一式から1度だけ読み、最後まで、これと見比べる
        self._name = self._source.name
        self._folder = self._kit.releases_folder / self._name
        self._files: dict[str, str] = {}
        self._table = b""
        # 書き始める前の、前からあるファイルの中身
        self._before: dict[str, str] = {}
        # 照合表と合わず、戻す先にできない版
        self._damaged: set[str] = set()
        # どこまで進んだか。保存先を確かめた、フォルダーを作り始めた、照合表を書き始めた
        self._identified = self._began = self._finishing = False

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
            problem = common.unexpected(self._report.stage, error)
            if self._began:
                problem.next = (problems.KEEP_RECORD,)
            self._explain(problem)
            return 1
        return 0

    # --- 操作 ---------------------------------------------------------

    def _check(self) -> None:
        self._inspect_kit()
        self._inspect_volume()
        if not self._exists():
            self._inspect_place()
            print("\n加えられます。何も書き込んでいません。")
            print(f"加えるには、次を実行します。\n  {self._guide('{add}')}")
            return
        self._report.heading(f"すでにある版 {self._name} の照合（何も書き込みません）")
        with self._report.step("永続領域から読み直す"):
            left = self._not_ready()
        if left:
            raise problems.release_exists(self._name, "送った版と同じものが、そろっていない", left)
        self._inspect_existing(self._kit.releases())
        count = len(self._all_files)
        print(f"\n加え終わっています。{count}件とも、送った版と一致しました。何も書き込んでいません。")
        self._show_ways()

    def _add(self) -> None:
        self._inspect_kit()
        self._inspect_volume()
        if self._exists():
            state = "照合表がある" if os.path.lexists(self._folder / CHECKSUMS) else "照合表がない"
            raise problems.release_exists(self._name, state)
        self._inspect_place()

        count, seconds = len(self._files), sum(_WAITS)
        self._report.heading(f"版 {self._name} を加えます（照合表は、最後に置きます）")
        self._make_folder()
        for name, wanted in self._files.items():
            self._put(name, wanted)
        if left := self._confirm(f"{count}件を、永続領域から読み直す", lambda: self._different(self._files)):
            raise problems.not_confirmed(self._name, seconds, left)
        self._confirm_existing("前からあるファイルを読み直す")

        self._finishing = True
        self._put(CHECKSUMS, self._all_files[CHECKSUMS])
        if left := self._confirm(f"照合表と{count}件を、もう一度読み直す", self._not_ready):
            raise problems.table_not_confirmed(self._name, seconds, left)
        self._confirm_existing("前からあるファイルを、もう一度読み直す")
        print(
            f"\n加え終わりました。{count + 1}件とも、永続領域から読み直して、送った版と一致しました。"
            f"前からある{len(self._before)}件は、変わっていません。"
        )
        self._show_ways()

    def _show_ways(self) -> None:
        print(f"版を指定せずに起動すると、{self._chosen()} が使われます。")
        if back := self._way_back():
            print(f"前の版に戻すときは、次を実行します。\n  {back}")

    # --- 点検 ---------------------------------------------------------

    def _inspect_kit(self) -> None:
        """送った版が、そろっていて、壊れていないか。"""
        self._report.heading("加える版の点検")
        folder = self._source
        if not RELEASE_NAME.fullmatch(self._name):
            raise problems.kit_not_found(folder, "フォルダーの名前が、版の名前ではない")
        data = read_small(folder / CHECKSUMS)
        files = read_checksums(data.decode("utf-8", errors="replace")) if data else None
        if data is None or files is None:
            raise problems.kit_not_found(folder, "照合表 checksums.txt がないか、途中で切れている")
        self._table, self._files = data, dict(sorted(files.items()))
        left = _compare(folder, self._all_files)
        if data != write_checksums(self._name, files).encode():
            left.insert(0, f"{CHECKSUMS}：版の名前か、書き方が違います")
        if left:
            raise problems.kit_broken(self._name, left)
        # 一覧表の版の名前、部品の大きさとハッシュ値も、復元するときと同じ決まりで確かめる
        release = Release(self._name, folder, files)
        try:
            manifest = self._kit.manifest(release)
            self._kit.check_parts(release, list(manifest.parts))
        except Problem as problem:
            raise problems.kit_broken(self._name, [problem.cause, problem.raw]) from None
        self._report.found("加える版", OK, f"{self._name}（{manifest.created_at[:10]} に準備）")
        detail = f"{len(self._all_files)}件、{size(self._bytes)}。中身まで照合表と一致"
        self._report.found("送った一式", OK, detail)

    def _inspect_volume(self) -> None:
        """加える先が、指定された保存先そのものか。"""
        self._report.heading("加える先の点検（何も書き込みません）")
        area = Area(self._options.temporary)
        preflight = Preflight(self._kit, area, self._machine, self._report, rehearsal=self._options.rehearsal)
        preflight.source(self._options.volume_id)
        self._identified = True
        if Path(os.path.realpath(self._source)).is_relative_to(os.path.realpath(self._kit.root)):
            raise problems.kit_on_volume(self._source)

    def _inspect_place(self) -> None:
        """番号、前からある版とそのファイル、空き。"""
        releases = self._kit.releases()
        if releases and releases[0].name[:4] >= self._name[:4]:
            raise problems.release_not_newer(self._name, releases[0].name)
        self._inspect_existing(releases)
        detail = f"{self._name}。同じ名前のフォルダーはなく、番号はいちばん大きい"
        self._report.found("新しく作るフォルダー", OK, detail)
        needed, free = self._bytes, self._machine.free_bytes(self._kit.setup)
        if free >= needed:
            self._report.found("永続領域の空き", OK, f"{size(free)}。これから書くのは {size(needed)}")
        elif self._options.skip_space_check:
            self._report.found("永続領域の空き", NOTE, f"{size(free)} と表示される。指定により、そのまま続ける")
        else:
            raise problems.not_enough_space(self._kit.setup, needed, free)

    def _inspect_existing(self, releases: list[Release]) -> None:
        """前からあるファイルを読み、前からある版が、戻す先として使えるかを調べる。"""
        with self._report.step("前からあるファイルを読む"):
            self._before = self._existing()
        wrong = [f"{name}：{found}" for name, found in self._before.items() if not _SHA256.fullmatch(found)]
        if wrong:
            raise problems.existing_unreadable(wrong)
        for release in releases:
            if release.name != self._name:
                self._inspect_release(release)
        if not self._previous():
            self._report.found("戻せる版", NOTE, "ない。新しい版が使えないときに、戻す先がない")

    def _inspect_release(self, release: Release) -> None:
        if release.checksums is None:
            detail = f"{release.name}。準備が途中で止まっているため、使われない"
            self._report.found("前からある版", NOTE, detail)
            return
        rows = release.checksums.items()
        wrong = [name for name, value in rows if self._before.get(f"{RELEASES}/{release.name}/{name}") != value]
        if wrong:
            self._damaged.add(release.name)
            detail = f"{len(wrong)}件が照合表と違い、戻す先にできない（{wrong[0]} など）"
            self._report.found("前からある版", NOTE, f"{release.name}。{detail}")
        else:
            detail = f"{len(rows)}件とも、中身まで照合表と一致"
            self._report.found("前からある版", OK, f"{release.name}。{detail}")

    # --- 書き込み -------------------------------------------------------

    def _make_folder(self) -> None:
        """1つ上のフォルダーは作らない。永続領域が外れたあとの、同じ名前の空の場所に書かないため。"""
        self._began = True
        try:
            self._folder.mkdir()
        except FileExistsError:
            self._began = False
            raise problems.release_exists(self._name, "点検した後に現れた") from None
        except OSError as error:
            self._began = os.path.lexists(self._folder)
            stopped = problems.not_written if self._began else problems.folder_not_made
            raise stopped(self._folder, error) from None

    def _put(self, name: str, wanted: str) -> None:
        try:
            with self._report.step(f"{name} を書く"):
                found = store.add_file(self._folder / name, self._source / name)
        except OSError as error:
            raise problems.not_written(self._folder / name, error) from None
        if found != wanted:
            raise problems.kit_changed(name)

    # --- 読み直しての照合 --------------------------------------------------

    @property
    def _all_files(self) -> dict[str, str]:
        """照合表も含めた、加える版のすべてのファイル。"""
        return {**self._files, CHECKSUMS: hashlib.sha256(self._table).hexdigest()}

    @property
    def _bytes(self) -> int:
        return sum(os.stat(self._source / name).st_size for name in self._all_files)

    def _confirm(self, about: str, look: Callable[[], list[str]]) -> list[str]:
        """食い違いがなくなるまで、決めた回数だけ待って読み直す。なくならなければ、残った食い違いを返す。"""
        for wait in (*_WAITS, None):
            with self._report.step(about):
                left = look()
            if not left or wait is None:
                break
            more = f"（ほか{len(left) - 1}件）" if len(left) > 1 else ""
            print(f"    まだ確かめられません。{left[0]}{more}。{wait}秒後に、読み直します。", flush=True)
            time.sleep(wait)
        return left

    def _confirm_existing(self, about: str) -> None:
        if left := self._confirm(about, self._changed):
            # 変わったファイルのある版は、戻す先として案内しない
            self._damaged |= {line.split("/")[1] for line in left if line.startswith(f"{RELEASES}/")}
            raise problems.existing_changed(left)

    def _different(self, files: Mapping[str, str]) -> list[str]:
        return _compare(self._folder, files)

    def _not_ready(self) -> list[str]:
        """全部がそろい、版を指定せずに起動したときに、この版（か、もっと新しい版）が選ばれるか。"""
        left = self._different(self._all_files)
        if not left and ((chosen := self._chosen()) is None or chosen < self._name):
            left.append(f"{self._name}：まだ選ばれません（いま選ばれる版：{chosen or 'なし'}）")
        return left

    def _existing(self) -> dict[str, str]:
        """前からあるファイルの中身。モデルは大きく、この操作では近づかないので、読まない。"""
        setup, found = self._kit.setup, {}

        def unreadable(error: OSError) -> None:
            found[f"{Path(error.filename or setup).name}（フォルダー）"] = _reason(error)

        for folder, folders, names in os.walk(setup, onerror=unreadable):
            # 加えている版だけを除く。ほかに何かが増えても、減っても分かるようにする
            folders[:] = sorted(name for name in folders if Path(folder, name) != self._folder)
            for name in sorted(names):
                path = Path(folder, name)
                found[path.relative_to(setup).as_posix()] = _digest(path)
        return found

    def _changed(self) -> list[str]:
        now = self._existing()
        return [
            f"{name}：{'増えています' if name not in self._before else _gap(now.get(name, 'なくなっています'))}"
            for name in sorted({*now, *self._before})
            if now.get(name) != self._before.get(name)
        ]

    def _exists(self) -> bool:
        """同じ名前のものがあるか。反映が遅れて、一覧と食い違うこともあるので、両方で調べる。

        先に、その名前だけを調べる。フォルダーではないものがあると、Linuxでは、版の一覧を読むところで止まるため。
        """
        return os.path.lexists(self._folder) or self._name in {release.name for release in self._kit.releases()}

    def _chosen(self) -> str | None:
        """版を指定せずに起動したときに、使われる版。"""
        try:
            return self._kit.choose(None)[0].name
        except Problem:
            return None

    # --- 表示 ---------------------------------------------------------

    def _previous(self) -> Release | None:
        """戻す先。加える版より前の、準備が完了している、いちばん新しい版。"""
        if not self._identified:
            return None
        try:
            releases = self._kit.releases()
        except Problem:
            return None
        for release in releases:
            if release.checksums and release.name < self._name and release.name not in self._damaged:
                return release
        return None

    def _way_back(self) -> str | None:
        """前の版で起動するコマンド。新しい版のファイルを使わないように、前からある入口から、版を指定する。"""
        if not (previous := self._previous()):
            return None
        entry = self._kit.setup / _ENTRY
        if not entry.is_file():
            entry = previous.folder / _ENTRY
        return f"sh {quoted(str(entry))} start --release {previous.name} {self._places}"

    @property
    def _places(self) -> str:
        options = self._options
        rows = (
            ("--persistent", options.persistent),
            ("--temporary", options.temporary),
            ("--volume-id", options.volume_id),
        )
        return " ".join(f"{name} {quoted(str(value))}" for name, value in rows)

    def _guide(self, text: str) -> str:
        """案内の `{check}` と `{add}` を、そのまま実行できるコマンドに置き換える。加える版は、必ず同じになる。"""
        for name in _COMMANDS:
            text = text.replace(f"{{{name}}}", f"{{me}} {name}")
        return fit(text, f"sh {quoted(str(self._source / _ENTRY))} release {self._places}", rehearsal=False)

    def _effects(self) -> list[str]:
        """影響を受けた範囲。決まり文句ではなく、いまの状態を調べて伝える。"""
        if not self._began:
            return ["永続領域には、何も書き込んでいません。"]
        chosen = self._chosen()
        if chosen == self._name:
            state = "照合表まで置いてあるので、版を指定せずに起動すると、この版が選ばれます。"
        elif self._finishing:
            state = "照合表を書き始めた後に止まったため、いまは選ばれなくても、後から選ばれることがあります。"
        else:
            state = "照合表を置いていないので、使われません。"
        lines = [
            f"書いたのは、{self._folder} の中だけです。前からあるファイルには、書き込んでいません。",
            f"版 {self._name} は、{state}",
        ]
        if chosen not in (None, self._name):
            lines.append(f"いま、版を指定せずに起動すると、{chosen} が選ばれます。")
        return lines

    def _rest(self) -> list[str]:
        """書き始めた後で止まったときに、どの失敗でも加える案内。"""
        if not self._began:
            return []
        lines = (problems.LOOK_AGAIN, problems.NEXT_NUMBER) if self._finishing else (problems.NEXT_NUMBER,)
        return [self._guide(line) for line in lines]

    def _explain(self, problem: Problem) -> None:
        remedies = [*map(self._guide, problem.next), *self._rest()]
        if back := self._way_back():
            remedies.append(f"前の版で使うときは、{back} を実行してください。")
        explain(problem, self._effects(), remedies)
        sys.stdout.flush()

    def _interrupted(self) -> None:
        print("\n中断しました。")
        for line in [*self._effects(), *self._rest()]:
            print(f"  {line}")
        if back := self._way_back():
            print(f"前の版で使うときは、次を実行します。\n  {back}")


def _digest(path: Path) -> str:
    """保存先から読み直したハッシュ値。読めなければ、その理由。"""
    store.drop_cache(path)
    try:
        return store.sha256(path)
    except OSError as error:
        return _reason(error)


def _reason(error: OSError) -> str:
    return "ありません" if isinstance(error, FileNotFoundError) else f"読み取れません（{original(error)}）"


def _gap(found: str) -> str:
    return "中身のハッシュ値が違います" if _SHA256.fullmatch(found) else found


def _compare(folder: Path, files: Mapping[str, str]) -> list[str]:
    """フォルダーの中身が `files`（名前とハッシュ値）のとおりか。違うところを、1件ずつ返す。"""
    try:
        listed = set(os.listdir(folder))
    except OSError as error:
        return [f"{folder.name}（フォルダー）：{_reason(error)}"]
    left = []
    for name, wanted in files.items():
        if (found := _digest(folder / name)) != wanted:
            left.append(f"{name}：{_gap(found)}")
        elif name not in listed:
            left.append(f"{name}：読み取れますが、一覧に出ていません")
    return left + [f"{name}：照合表にないものです" for name in sorted(listed - set(files))]


def _parse(arguments: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog="restore release",
        description="PCから送った新しい版を、永続領域に加える。前からある版、入口、設定、モデルは変えない。",
        epilog="\n".join(f"  {pad(name, 16)}{text}" for name, text in _COMMANDS.items())
        + "\n\n送った一式の、版のフォルダーにある restore.sh から実行する。2つのPodから同時に実行しないこと。",
    )
    add = parser.add_argument
    add("command", nargs="?", choices=_COMMANDS, default="check", metavar="操作", help="下の一覧から1つ")
    add("--persistent", type=place, required=True, metavar="フォルダー",
        help="永続領域のマウント先。この中の setup/releases に加える")  # fmt: skip
    add("--temporary", type=place, required=True, metavar="フォルダー",
        help="一時領域。前の版で使うコマンドを示すために使い、ここでは何も書き込まない")  # fmt: skip
    add("--volume-id", required=True, type=_volume_id, metavar="番号", help="保存先の識別番号")
    add("--from", dest="source", type=place, metavar="フォルダー",
        help="加える版のフォルダー（初期値は、実行した restore.sh があるフォルダー）")  # fmt: skip
    add("--skip-space-check", action="store_true", help="add で、空き容量が足りないと表示されても続ける")
    add("--rehearsal", action="store_true", help="予行演習。普通のフォルダーをボリュームの代わりに使う")
    add("--entry", default="", help=argparse.SUPPRESS)
    options = parser.parse_args(arguments)
    if options.skip_space_check and options.command != "add":
        parser.error("--skip-space-check を付けられるのは、add のときです。")
    if options.source is None:
        # restore.sh は、一式の中のいちばん新しい版の本体を動かす。加えるのは、利用者が名前を書いた方にする
        options.source = place(str(Path(options.entry or sys.argv[0]).parent))
    return options


def _volume_id(value: str) -> str:
    if not VOLUME_ID.fullmatch(value):
        raise argparse.ArgumentTypeError("識別番号の形ではありません。")
    return value


def main(arguments: Sequence[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    return Session(_parse(arguments)).run()
