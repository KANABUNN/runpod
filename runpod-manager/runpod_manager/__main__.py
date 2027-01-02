"""`python -m runpod_manager` で起動する。"""

import argparse
import sys
from pathlib import Path

MIN_PYTHON = (3, 12)


def _port(value: str) -> int:
    port = int(value)
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("1024〜65535 の番号を指定してください。")
    return port


def main() -> int:
    if sys.version_info < MIN_PYTHON:
        found = ".".join(map(str, sys.version_info[:3]))
        print(f"Python 3.12 以上が必要です（見つかった版： {found}）。", file=sys.stderr)
        return 1
    # 出力先が日本語を表せない文字コードでも、途中で止まらないようにする
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    from .modes import Mode
    from .web import launcher

    parser = argparse.ArgumentParser(
        prog="python -m runpod_manager",
        description="Runpod 統合管理画面。指定しなければデモ（実機未接続）で起動する。",
    )
    parser.add_argument(
        "--mode",
        type=Mode,
        choices=list(Mode),
        default=Mode.DEMO,
        help="demo は架空のデータで動くデモ、gemma は実モデル用（初期値 %(default)s）。"
        "起動した後に、画面から変えることはできない",
    )
    parser.add_argument(
        "--port", type=_port, default=launcher.DEFAULT_PORT, help="ポート番号（初期値 %(default)s）"
    )
    parser.add_argument("--no-open", action="store_true", help="ブラウザーを自動で開かない")
    parser.add_argument("--stop", action="store_true", help="起動中の管理画面を終了する")
    parser.add_argument(
        "--settings-dir",
        type=Path,
        default=launcher.SETTINGS_DIR,
        metavar="フォルダー",
        help="配色の選択を残す場所（通常は指定不要。試験で使う）",
    )
    live = parser.add_argument_group("実モデル用（--mode gemma のときだけ）")
    live.add_argument(
        "--models-dir", type=Path, metavar="フォルダー", help="準備を終えたモデルの置き場所"
    )
    live.add_argument(
        "--work-dir", type=Path, metavar="フォルダー", help="推論サーバーを展開する、一時領域の場所"
    )
    live.add_argument(
        "--rehearsal", type=Path, metavar="フォルダー", help="模擬試験の用意がある場所（試験で使う）"
    )
    args = parser.parse_args()
    if args.stop:
        return launcher.stop(args.port)
    places = (args.models_dir, args.work_dir, args.rehearsal)
    if args.mode is Mode.DEMO and any(places):
        parser.error("--models-dir、--work-dir、--rehearsal は、--mode gemma のときだけ指定できます。")
    return launcher.serve(
        args.port,
        open_page=not args.no_open,
        settings_dir=args.settings_dir,
        mode=args.mode,
        connection=launcher.Connection(
            models=args.models_dir,
            work=args.work_dir or launcher.WORK_DIR,
            rehearsal=args.rehearsal,
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
