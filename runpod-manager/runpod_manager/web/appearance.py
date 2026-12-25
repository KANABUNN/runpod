"""画面の配色の選択。

次回の起動へ引き継ぐため、このPCのファイルに `{"theme": "dark"}` のような1項目だけを残す。
入力した文章、選んだファイル、Podの状態は書かない。
"""

import contextlib
import json
from pathlib import Path
from typing import Any

THEMES = {"auto": "自動", "light": "ライト", "dark": "ダーク"}
DEFAULT_THEME = "auto"
FILE_NAME = "appearance.json"

# index.html に書いてある、配色を決めていないときの目印
_ROOT = '<html lang="ja" data-theme="auto">'
_SCHEME = '<meta name="color-scheme" content="light dark">'


class Appearance:
    def __init__(self, folder: Path | None = None) -> None:
        self._folder = folder
        self.theme = self._load()
        # いまの選択を、次回の起動へ引き継げるか
        self.saved = True

    def choose(self, theme: str) -> None:
        """選択を反映する。保存できなくても、起動している間は選択どおりに動く。"""
        self.theme = theme
        self.saved = self._save()

    def view(self) -> dict[str, Any]:
        return {"theme": self.theme, "saved": self.saved}

    def paint(self, page: bytes) -> bytes:
        """ページを返す時点で配色を決めておき、開いた直後に白く光るのを防ぐ。"""
        if self.theme == DEFAULT_THEME:
            return page
        text = page.decode("utf-8")
        for mark, chosen in (
            (_ROOT, _ROOT.replace("auto", self.theme)),
            (_SCHEME, _SCHEME.replace("light dark", self.theme)),
        ):
            if mark not in text:
                raise ValueError(f"index.html に配色の目印がありません：{mark}")
            text = text.replace(mark, chosen, 1)
        return text.encode("utf-8")

    def _load(self) -> str:
        """読めない、壊れている、知らない値のときは「自動」にする。"""
        if self._folder is None:
            return DEFAULT_THEME
        try:
            data = json.loads((self._folder / FILE_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return DEFAULT_THEME
        theme = data.get("theme") if isinstance(data, dict) else None
        return theme if isinstance(theme, str) and theme in THEMES else DEFAULT_THEME

    def _save(self) -> bool:
        if self._folder is None:
            return False
        # 書いている途中で終了しても、前の内容が壊れないように置き換える
        draft = self._folder / f"{FILE_NAME}.new"
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            draft.write_text(json.dumps({"theme": self.theme}) + "\n", encoding="utf-8")
            draft.replace(self._folder / FILE_NAME)
        except OSError:
            with contextlib.suppress(OSError):
                draft.unlink(missing_ok=True)
            return False
        return True
