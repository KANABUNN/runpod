"""`python -m rehearsal 操作` で動かす。Windowsでは `.\\rehearsal.ps1 操作` を使う。"""

import sys
from collections.abc import Sequence
from pathlib import Path

if sys.version_info < (3, 12):
    sys.exit("Python 3.12 以上が必要です（見つかった版： " + ".".join(map(str, sys.version_info[:3])) + "）。")

from prepare.__main__ import described
from restore.cli import Parser, fit, port_number
from restore.report import explain, pad

from .stage import DEFAULT_FOLDER, PORTS, STAGE, Stage

_OWN = {
    "prepare": "復元用の一式と、ダミーのモデルを用意する。初回は約80MBを取得する",
    "check": "復元できるかを点検する。永続領域と一時領域には、何も書き込まない",
    "start": "足りないものだけを復元して、管理画面とJupyterLabを起動する",
    "open": "管理画面とJupyterLabを、Chromeで開く",
    "status": "起動の状態と、復元済みの版を表示する",
    "stop": "管理画面とJupyterLabを終了する。作業フォルダーのファイルは残る",
    "switch": "復元済みの別の版に切り替える（例：switch 0001-0.3.1）",
    "save-settings": "JupyterLabの設定だけを、永続領域に控える。ノートやテキストは控えない",
    "reset": "一時領域だけを空にする。Podを停止したときと同じく、作業フォルダーのファイルも消える",
}


def _parser() -> Parser:
    parser = Parser(
        prog="rehearsal.ps1",
        description="復元の予行演習。このPCの専用フォルダーだけを使い、Runpodには接続しない。",
        epilog="\n".join(f"  {pad(name, 16)}{text}" for name, text in _OWN.items()),
    )
    add = parser.add_argument
    add("command", choices=_OWN, metavar="操作", help="下の一覧から1つ")
    add("version", nargs="?", metavar="版", help="switch で使う版")
    add("--folder", type=Path, default=DEFAULT_FOLDER, metavar="フォルダー", help="予行演習に使う場所（初期値 .rehearsal）")
    add("--release", metavar="版", help="start と check で使う版（初期値はいちばん新しい版）")
    add("--simulate-free-mib", metavar="MiB", help="start と check で、空き容量をこの値に見せかける")
    add("--manager-port", type=port_number, metavar="番号", help="管理画面のポート（初期値 8795）。次からも使う")
    add("--jupyter-port", type=port_number, metavar="番号", help="JupyterLabのポート（初期値 8895）。次からも使う")
    add("--offline", action="store_true", help="prepare で、外部に接続せず、取得済みのファイルだけを使う")
    add("--linux", action="store_true", help="prepare で、Linux（Pod）用のものも一緒に用意する")
    add("--yes", action="store_true", help="reset で、確認せずに消す")
    return parser


def main(arguments: Sequence[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    options = _parser().parse_args(arguments)
    stage = Stage(options.folder.absolute())
    try:
        if options.command == "prepare":
            stage.prepare(offline=options.offline, linux=options.linux)
        stage.choose_ports({name: value for name in PORTS if (value := getattr(options, name))})
        match options.command:
            case "prepare":
                print(f"次は、{stage.called_as} start を実行してください。")
                return 0
            case "open":
                return stage.open()
            case "reset":
                return stage.reset(ask=not options.yes)
            case command:
                given = [options.version] if options.version else []
                for name in ("release", "simulate_free_mib"):
                    if value := getattr(options, name):
                        given += [f"--{name.replace('_', '-')}", value]
                return stage.run(command, *given)
    except KeyboardInterrupt:
        print("\n中断しました。もう一度実行すると、続きから進みます。")
        return 130
    except Exception as error:
        problem = described(error, STAGE)
        effect = problem.effect or "予行演習のフォルダーと、取得したファイルの置き場所のほかには、何も書き込んでいません。"
        explain(problem, [effect], [fit(line, stage.called_as, rehearsal=True) for line in problem.next])
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
