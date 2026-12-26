"""日本語で使うための設定と、その確認。

確認（`probe`）は、復元したPythonで動かす。JupyterLabと日本語パックが同じ環境に入っているか、
日本語のファイル名を扱えるか、フォントに日本語の文字がそろっているかを、実際に試す。
"""

import json
import os
import shutil
import struct
import subprocess
import sys
from collections.abc import Callable
from importlib import metadata, util
from pathlib import Path
from xml.sax.saxutils import escape

from . import problems
from .area import Area
from .report import NG, OK, UNKNOWN, Finding
from .runtime import Runtime, lab_environment

LANGUAGE = "ja_JP"
_PACK = "jupyterlab-language-pack-ja-JP"
# JupyterLabの画面の上に並ぶメニュー
MENU = {
    "File": "ファイル", "Edit": "編集", "View": "表示", "Run": "実行", "Kernel": "カーネル",
    "Tabs": "タブ", "Settings": "設定", "Help": "ヘルプ",
}  # fmt: skip
# 利用者が選ぶまでの既定の設定。外部への問い合わせ（お知らせと更新の確認）もしない
LAB_DEFAULTS = {
    "@jupyterlab/translation-extension:plugin": {"locale": LANGUAGE},
    "@jupyterlab/apputils-extension:notification": {"fetchNews": "false", "checkForUpdates": False},
}
# 作業フォルダーに置く案内
GUIDE = "はじめにお読みください.md"
# 案内の原文。置く側（make_notebooks）も、書き換えられたかを見分ける側（guide_is_untouched）も、これだけを使う
_GUIDE_DATA = """# はじめにお読みください

このフォルダーは**一時領域**にあります。ここのファイルが残るかどうかは、操作によって違います。

- `stop`（管理画面とJupyterLabを終了する）… 残ります。もう一度 `start` を実行すると、また開けます。
- Podの停止や作り直し … **消えます。**
- `reset`（予行演習で、一時領域を空にする）… **消えます。**
- `save-settings` … ここのファイルは控えません。永続領域に控えるのは、JupyterLabの設定（配色や文字の大きさなど）だけです。

残したいファイルは、消える前に手元のPCへ保存してください。左側の一覧で右クリックし、「ダウンロード」を選びます。
保存したら、手元で開いて中身を確かめてください。

日本語や空白を含むファイル名も、そのまま使えます。
""".encode()
# 文字コードの違いで壊れやすい文字、環境依存の文字、4バイトの文字
_SAMPLE = "日本語 かな カナ ｶﾅ 〜 − ① ㈱ 髙 﨑 𠮷 😀"
_FILE_NAME = "日本語 の ファイル（確認用）①.txt"
# 確認が終わらないときに、あきらめるまでの時間
_PROBE_SECONDS = 300

_FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
  <dir>{folder}</dir>
  <cachedir prefix="xdg">fontconfig</cachedir>
</fontconfig>
"""


def configure(runtime: Runtime) -> None:
    """既定の表示言語とフォントを決める。書き込むのは、版のフォルダーの中だけ。"""
    runtime.lab_defaults.mkdir(parents=True, exist_ok=True)
    text = json.dumps(LAB_DEFAULTS, ensure_ascii=False, indent=2) + "\n"
    (runtime.lab_defaults / "overrides.json").write_text(text, encoding="utf-8")
    text = _FONTS_CONF.format(folder=escape(str(runtime.fonts)))
    runtime.fonts_conf.write_text(text, encoding="utf-8")


def make_notebooks(area: Area) -> None:
    """作業フォルダーを用意する。すでにあれば、中のファイルには触れない。"""
    if not area.notebooks.exists():
        area.notebooks.mkdir()
        (area.notebooks / GUIDE).write_bytes(_GUIDE_DATA)


def guide_is_untouched(area: Area) -> bool:
    """案内が、置いたときの内容のままか。読み取れないときは、そのままとはみなさず OSError を伝える。"""
    with (area.notebooks / GUIDE).open("rb") as file:
        return file.read(len(_GUIDE_DATA) + 1) == _GUIDE_DATA


def examine(area: Area, runtime: Runtime) -> list[Finding]:
    """復元したPythonで、日本語が使えるかを確かめる。1つでも不合格なら、理由を伝えて止まる。"""
    command = [runtime.python, "-I", "-X", "utf8", runtime.restorer, "probe", runtime.folder, area.work]
    try:
        result = subprocess.run(
            [str(part) for part in command],
            env=lab_environment(area, runtime),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise problems.japanese_failed([f"{_PROBE_SECONDS}秒たっても、確認が終わりません"]) from None
    try:
        findings = [Finding(**row) for row in json.loads(result.stdout)]
    except (ValueError, TypeError):
        raise problems.japanese_failed([f"確認の処理が終了コード {result.returncode} で止まりました"], result.stderr) from None
    if failed := [f"{finding.label}：{finding.detail}" for finding in findings if finding.result == NG]:
        raise problems.japanese_failed(failed)
    return findings


# --- ここから下は、復元したPythonで動く ----------------------------------


def probe(folder: Path, work: Path) -> list[Finding]:
    runtime = Runtime(folder)
    checks: list[tuple[str, Callable[[], str]]] = [
        ("文字コード", _encoding),
        ("日本語のファイル名", lambda: _file_name(work)),
        ("JupyterLabと日本語パック", lambda: _pack(runtime)),
        ("メニューの訳文", _menu),
        ("日本語フォント", lambda: _fonts(runtime)),
    ]
    findings = []
    for label, check in checks:
        try:
            findings.append(Finding(label, OK, check()))
        except Exception as error:  # 1つの確認が止まっても、残りの結果を伝える
            findings.append(Finding(label, NG, str(error) or type(error).__name__))
    if os.name != "nt":
        findings.append(_font_search())
    return findings


def _expect(condition: object, detail: str) -> None:
    if not condition:
        raise ValueError(detail)


def _encoding() -> str:
    found = {sys.getfilesystemencoding(), sys.stdout.encoding, open(os.devnull).encoding}
    _expect({name.lower().replace("_", "-") for name in found} == {"utf-8"}, f"UTF-8ではありません（{found}）")
    return "ファイル名、ファイルの中身、画面への出力が、どれもUTF-8"


def _file_name(work: Path) -> str:
    path = work / _FILE_NAME
    path.write_text(_SAMPLE, encoding="utf-8")
    _expect(_FILE_NAME in os.listdir(work), "一覧に、付けたとおりの名前で出てきません")
    _expect(path.read_text(encoding="utf-8") == _SAMPLE, "読み直すと、内容が変わっています")
    path.unlink()
    return "日本語と空白を含む名前で保存し、同じ名前と内容で読み直せた"


def _pack(runtime: Runtime) -> str:
    """日本語パックが、JupyterLabと同じ環境の、同じ系列の版か。"""
    lab, pack = metadata.version("jupyterlab"), metadata.version(_PACK)
    _expect(lab.split(".")[:2] == pack.split(".")[:2], f"系列が違います（JupyterLab {lab}、日本語パック {pack}）")
    prefix = os.path.realpath(runtime.prefix)
    for name in ("jupyterlab", _PACK.replace("-", "_")):
        spec = util.find_spec(name)
        _expect(spec and spec.origin, f"{name} が見つかりません")
        place = os.path.realpath(spec.origin)
        _expect(os.path.commonpath([prefix, place]) == prefix, f"{name} が、復元した環境の外にあります（{place}）")
    [entry] = metadata.entry_points(group="jupyterlab.languagepack", name=LANGUAGE)
    entry.load()
    return f"JupyterLab {lab} と日本語パック {pack} が、同じ環境にある"


def _menu() -> str:
    from jupyterlab_server.translation_utils import get_language_pack

    data, message = get_language_pack(LANGUAGE)
    _expect(not message, message)
    words = data["jupyterlab"]
    for source, wanted in MENU.items():
        found = words.get(f"menu\x04{source}", [None])[0]
        _expect(found == wanted, f"「{source}」の訳が「{wanted}」ではなく「{found}」です")
    return "、".join(MENU.values())


def characters(font: bytes) -> set[int]:
    """フォントが字形を持つ文字。4バイトの文字も入る形式（cmapの形式12）の表を読む。"""
    for index in range(struct.unpack_from(">H", font, 4)[0]):
        tag, _, start, _ = struct.unpack_from(">4sIII", font, 12 + 16 * index)
        if tag == b"cmap":
            break
    else:
        raise ValueError("文字の対応表がありません")
    for index in range(struct.unpack_from(">H", font, start + 2)[0]):
        table = start + struct.unpack_from(">I", font, start + 8 + 8 * index)[0]
        if struct.unpack_from(">H", font, table)[0] == 12:
            groups = struct.unpack_from(">I", font, table + 12)[0]
            ranges = (struct.unpack_from(">II", font, table + 16 + 12 * group) for group in range(groups))
            return {code for first, last in ranges for code in range(first, last + 1)}
    raise ValueError("文字の対応表が、読める形式ではありません")


def common_characters() -> set[int]:
    """JIS X 0208 の全文字（常用漢字、かな、記号など6,879字）。"""
    found = set()
    for row in range(0xA1, 0xFF):
        for column in range(0xA1, 0xFF):
            try:
                found.add(ord(bytes([row, column]).decode("euc_jp")))
            except UnicodeDecodeError:
                pass
    return found


def _fonts(runtime: Runtime) -> str:
    wanted = common_characters()
    fonts = sorted(runtime.fonts.glob("*.otf"))
    _expect(fonts, "フォントがありません")
    for font in fonts:
        missing = wanted - characters(font.read_bytes())
        _expect(not missing, f"{font.name} に、{len(missing)}字が足りません（{chr(min(missing, default=32))} など）")
    return f"{'、'.join(font.stem for font in fonts)} に、JIS X 0208 の{len(wanted):,}字がすべてある"


def _font_search() -> Finding:
    """グラフなどを描くソフトがフォントを探す仕組み（fontconfig）で、日本語フォントが見つかるか。"""
    label = "フォントの検索"
    command = shutil.which("fc-match")
    if command is None:
        return Finding(label, UNKNOWN, "この環境にはfontconfigがなく、確かめていない")
    result = subprocess.run(
        [command, "--format=%{family[0]}\n%{file}", ":lang=ja"], capture_output=True, text=True, timeout=60
    )
    # 名前にも場所にも空白が入ることがあるため、改行で分ける
    family, _, file = result.stdout.partition("\n")
    if result.returncode or not file or ord("日") not in _glyphs(Path(file)):
        return Finding(label, NG, f"日本語フォントが見つかりません（{result.stdout or result.stderr}）")
    return Finding(label, OK, f"日本語には {family} が選ばれる")


def _glyphs(path: Path) -> set[int]:
    try:
        return characters(path.read_bytes())
    except (OSError, ValueError, struct.error):
        # .ttc など、ここでは読めない形式。fontconfigが日本語用だと判断したものを信じる
        return {ord("日")} if path.suffix.lower() == ".ttc" else set()
