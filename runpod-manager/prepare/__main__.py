"""`python -m prepare --to フォルダー` で、復元用の一式を準備する。"""

import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

if sys.version_info < (3, 12):
    sys.exit("Python 3.12 以上が必要です（見つかった版： " + ".".join(map(str, sys.version_info[:3])) + "）。")

from restore.cli import Parser
from restore.problems import Problem, original, size, unexpected
from restore.report import explain

from .bundle import PROJECT, Bundle
from .fetch import fetch
from .place import Place
from .sources import Sources

DOWNLOADS = PROJECT / ".downloads"
STAGE = "一式の準備"


def described(error: Exception, stage: str = STAGE) -> Problem:
    """利用者に伝える説明。個別に用意していない失敗も、日本語で伝える。"""
    if isinstance(error, Problem):
        return error
    if not isinstance(error, OSError):
        return unexpected(stage, error)
    return Problem(
        "FILES_FAILED",
        stage,
        "ファイルの読み書きに失敗しました。",
        ("書き込む場所の、空き容量、権限、同じ名前のファイルがないかを確かめて、もう一度実行してください。",),
        raw=original(error),
    )


def prepare(
    to: Path, targets: list[str], *, downloads: Path = DOWNLOADS, offline: bool = False, new: bool = False
) -> tuple[str, str]:
    """一式を準備し、識別番号と版の名前を返す。"""
    started = time.perf_counter()
    sources, place = Sources(), Place(to)
    volume_id = place.open(new=new)
    items = sources.items(targets)
    print(f"配布物を確かめています（{len(items)}件、{size(sum(item.size for item in items))}）", flush=True)
    count, total = fetch(items, downloads, offline=offline)
    print(f"  取得したもの {count}件、{size(total)}。残りは取得済みのものを使います。", flush=True)
    print("一式を作り、保存先に書いて、読み直して照合しています", flush=True)
    with tempfile.TemporaryDirectory(prefix="runpod-manager-prepare-") as work:
        release, added = place.add(Bundle(sources, targets, downloads, Path(work)))
    place.add_common(volume_id)
    if added:
        print(f"  版 {release} を準備しました。")
    else:
        print(f"  同じ中身の版 {release} が壊れずに残っているため、新しい版は作っていません。")
    if unfinished := place.unfinished():
        print(f"  途中で止まった版が残っています。使われないため、消してもかまいません：{'、'.join(unfinished)}")
    print(f"準備ができました（{time.perf_counter() - started:.1f}秒）。")
    print(f"  保存先    {to}")
    print(f"  識別番号  {volume_id}")
    return volume_id, release


def main(arguments: Sequence[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    known = list(Sources().targets)
    parser = Parser(prog="python -m prepare", description="復元用の一式を準備する。インターネットから配布物を取得する。")
    add = parser.add_argument
    add("--to", type=Path, required=True, metavar="フォルダー", help="保存先。中に setup と models を作る")
    add("--target", action="append", choices=known, help="復元する環境（初期値は linux-x86_64）。複数回指定できる")
    add("--downloads", type=Path, default=DOWNLOADS, metavar="フォルダー", help="取得したファイルの置き場所")
    add("--offline", action="store_true", help="外部に接続せず、取得済みのファイルだけを使う")
    add("--new", action="store_true", help="ほかのファイルがある場所を、初めて使う")
    options = parser.parse_args(arguments)
    try:
        prepare(
            options.to.absolute(),
            options.target or ["linux-x86_64"],
            downloads=options.downloads.absolute(),
            offline=options.offline,
            new=options.new,
        )
    except KeyboardInterrupt:
        print("\n中断しました。途中まで書いた版は使われません。もう一度実行すると、取得済みのものを使って続けます。")
        return 130
    except Exception as error:
        problem = described(error)
        explain(problem, ["前からある版、設定、モデルは変えていません。"], problem.next)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
