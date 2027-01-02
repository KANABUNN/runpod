"""復元用の一式に入るファイルの一覧（docs/復元用ファイルの一覧.md）を作り直す。

    python -m tools.make_kit_list

先に `python -m rehearsal prepare --linux` で、配布物を取得しておく。接続はしない。
"""

import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from prepare.__main__ import DOWNLOADS
from prepare.bundle import PROJECT, Bundle, entry_script
from prepare.fetch import fetch
from prepare.sources import Sources
from restore.problems import Problem, size
from runpod_manager import __version__

PLACE = PROJECT / "docs" / "復元用ファイルの一覧.md"
_ABOUT = {
    "restorer": "復元処理、モデルの準備、新しい版を加える操作の本体",
    "manager": "統合管理画面（デモと実モデル用）",
    "japanese": "日本語フォント",
    "python": "Python本体",
    "packages": "JupyterLab、日本語パック、これらが使う部品（wheel）",
}
_LAYOUT = """```text
<永続領域>/                      Podでは、ボリュームのマウント先（想定は /workspace）
  models/                        モデル。復元処理は、中を読みも書きもしない
    <名前>/<リビジョン>/         model fetch が置いたもの。verified.json を最後に書くので、あれば照合が終わっている
  setup/
    volume.json                  この保存先の識別番号
    restore.sh                   復元の入口
    README.md                    使い方と、手動復旧の手順
    releases/<番号>-<版>/        1つの版。下の表のファイルと、manifest.json、checksums.txt
    settings/
      manager/appearance.json    管理画面の配色の選択。選んだときに作られる
      jupyterlab/<番号>/         JupyterLabの設定の控え。save-settings を実行したときに作られる
```"""


def _where(targets: Any, labels: dict[str, str]) -> str:
    """対象環境の短い名前。"""
    names = [labels[target] for target in ([targets] if isinstance(targets, str) else targets or labels)]
    return "共通" if len(names) == len(labels) else "、".join(names)


def make(sources: Sources, table: dict[str, Any]) -> str:
    labels = {id: target.label.partition("（")[0] for id, target in sources.targets.items()}
    items = {item.file: item for item in sources.items(list(sources.targets))}
    script = entry_script()
    digest = hashlib.sha256(script).hexdigest()
    lines = [
        "# 復元用ファイルの一覧",
        "",
        f"`python -m tools.make_kit_list` が書き出した、版 {__version__} の一式の内容です。",
        "同じ内容は、準備した一式の中の `manifest.json`（機械で読む一覧表）と `checksums.txt`（ハッシュ値）にも入ります。",
        "",
        "- 認証情報、会話履歴、個人の成果物は入っていません。",
        "- 外部の配布物は、配布用ZIPには含めていません。取得手順は [第3回開発報告書](第3回開発報告書.md) にあります。",
        f"- 中身を見分ける値（content）：`{table['content']}`",
        "",
        "## 置き場所",
        "",
        _LAYOUT,
        "",
        "## 1つの版に入るファイル",
        "",
        "| ファイル | 内容 | 対象環境 | 容量（バイト） | SHA-256 |",
        "|---|---|---|--:|---|",
    ]
    for part in table["parts"]:
        about = _ABOUT[part["id"]] + (f"。{len(part['files'])}ファイル" if part["files"] else "")
        lines.append(f"| `{part['file']}` | {about} | {_where(part['target'], labels)} | {part['size']:,} | `{part['sha256']}` |")
    lines += [
        "",
        "`restore.pyz`、`manager.zip`、`japanese.zip` は圧縮しているため、準備に使うPythonの版が違うと、書庫全体の容量とハッシュ値が"
        "変わることがあります。中のファイルの値は変わらないので、復元処理は、両方の値を一覧表と照合します。",
        "",
        "## 復元に必要な容量",
        "",
        "空き容量は、配布物の写し、展開したもの、導入後のファイル、ゆとりを合計した**見積もり**です。",
        "",
        "| 対象環境 | 条件 | 復元に必要な空き | 導入後のファイル | 版のフォルダーから数えた、いちばん長い名前 |",
        "|---|---|--:|--:|--:|",
    ]
    for id, row in table["targets"].items():
        after = f"{size(row['installed_bytes'])}、{row['installed_files']:,}件"
        lines.append(f"| {labels[id]} | {row['label']} | {size(row['needed_bytes'])} | {after} | {row['longest_path']}文字 |")
    lines += [
        "",
        "## 外部の配布物",
        "",
        f"{len(items)}件、合計 {size(sum(item.size for item in items.values()))}。どれも、大きさとSHA-256が一致したものだけを使います。",
        "取得元の固定表は `prepare/sources.json` です。",
        "",
        "| 名前 | 版 | ライセンス | 対象環境 | 取得元 | 容量（バイト） | SHA-256 |",
        "|---|---|---|---|---|--:|---|",
    ]
    for name, version, license, targets, item in _downloads(sources):
        lines.append(
            f"| {name} | {version} | {license} | {_where(targets, labels)} | [{item.file}]({item.url})"
            f" | {item.size:,} | `{item.sha256}` |"
        )
    lines += [
        "",
        "## 管理画面と復元処理",
        "",
        "このプロジェクトのソースから作るファイルです。",
        "",
        "| 書庫 | ファイル | 容量（バイト） | SHA-256 |",
        "|---|---|--:|---|",
        f"| なし | `restore.sh` | {len(script):,} | `{digest}` |",
    ]
    for part in table["parts"]:
        if part["id"] in ("restorer", "manager"):
            lines += [f"| `{part['file']}` | `{f['path']}` | {f['size']:,} | `{f['sha256']}` |" for f in part["files"]]
    return "\n".join(lines) + "\n"


def _downloads(sources: Sources):  # noqa: ANN202
    """外部の配布物。Python、フォント、wheelの順。"""
    table = json.loads((PROJECT / "prepare" / "sources.json").read_text(encoding="utf-8"))
    by_file = {item.file: item for item in sources.items(list(sources.targets))}
    for group in (table["python"], table["font"]):
        for row in group["files"]:
            targets = row.get("targets") or list(sources.targets)
            yield group["name"], group["version"], group["license"], targets, by_file[row["file"]]
    for row in table["packages"]:
        yield row["name"], row["version"], row["license"], row["targets"], by_file[row["file"]]


def build() -> str:
    sources = Sources()
    targets = list(sources.targets)
    fetch(sources.items(targets), DOWNLOADS, offline=True)
    with tempfile.TemporaryDirectory(prefix="runpod-manager-prepare-") as work:
        bundle = Bundle(sources, targets, DOWNLOADS, Path(work))
        return make(sources, json.loads(bundle.manifest(f"0001-{__version__}", "")))


def main() -> int:
    try:
        text = build()
    except Problem as problem:
        print(f"{problem.cause}\n先に python -m rehearsal prepare --linux を実行して、配布物を取得してください。")
        return 1
    PLACE.write_text(text, encoding="utf-8", newline="\n")
    print(f"書き出しました：{PLACE.relative_to(PROJECT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
