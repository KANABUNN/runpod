"""JupyterLabの画面を、利用者と同じようにマウスとキーボードで操作する部品。"""

import json
import time

from tests.e2e.cdp import Page, PageError

# 見えている部品のうち、文字が一致するものの中央。ほかの部品に覆われていれば、押せないとみなす
_PLACE = """
((selector, text) => {
  const el = [...document.querySelectorAll(selector)].find(
    (e) => e.checkVisibility() && (text === null || e.textContent.trim() === text));
  if (!el) return null;
  el.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
  const box = el.getBoundingClientRect();
  const [x, y] = [box.left + box.width / 2, box.top + Math.min(box.height / 2, 60)];
  const hit = document.elementFromPoint(x, y);
  return hit && (el.contains(hit) || hit.contains(el)) ? [x, y] : null;
})(%s, %s)
"""
_TEXTS = "[...document.querySelectorAll(%s)].filter((e) => e.checkVisibility()).map((e) => e.textContent.trim())"
# 前に出ているタブの中身だけを見る
_FRONT = ".lm-DockPanel-widget:not(.lm-mod-hidden)"
_TAB = ".lm-DockPanel-tabBar .lm-TabBar-tab.lm-mod-current"
_FILES = ".jp-DirListing-itemText"


class LabScreen:
    def __init__(self, page: Page, url: str) -> None:
        self.page = page
        self._url = url
        page.viewport(1360, 860)

    def open(self) -> None:
        self.page.goto(self._url)
        self.page.wait(
            f"{_TEXTS % json.dumps(_FILES)}.some(Boolean) && !document.querySelector('#jupyterlab-splash')",
            timeout=60,
            message="JupyterLabの画面と、ファイルの一覧が開く",
        )

    # --- 読み取り -----------------------------------------------------

    def texts(self, selector: str) -> list[str]:
        return self.page.evaluate(_TEXTS % json.dumps(selector))

    @property
    def menus(self) -> list[str]:
        return self.texts("#jp-MainMenu .lm-MenuBar-itemLabel")

    @property
    def files(self) -> list[str]:
        return self.texts(_FILES)

    @property
    def tabs(self) -> list[str]:
        return self.texts(".lm-DockPanel-tabBar .lm-TabBar-tabLabel")

    def wait_for_text(self, text: str) -> None:
        """開いているテキストの中身が `text` と同じになるまで待つ。"""
        lines = f"[...document.querySelectorAll('{_FRONT} .jp-FileEditor .cm-line')].map((e) => e.textContent)"
        self.page.wait(f"{lines}.join('\\n') === {json.dumps(text)}", message="開き直したテキストの中身")

    def fonts(self, selector: str) -> list[str]:
        """文字を描くのに、ブラウザーが実際に使ったフォント。"""
        self.page.call("CSS.enable")
        document = self.page.call("DOM.getDocument")["root"]["nodeId"]
        node = self.page.call("DOM.querySelector", nodeId=document, selector=selector)["nodeId"]
        used = self.page.call("CSS.getPlatformFontsForNode", nodeId=node)["fonts"]
        return [font["familyName"] for font in used]

    # --- 操作 ---------------------------------------------------------

    def click(self, selector: str, text: str | None = None, *, count: int = 1, timeout: float = 15) -> None:
        expression = _PLACE % (json.dumps(selector), json.dumps(text))
        end = time.monotonic() + timeout
        while not (place := self.page.evaluate(expression)):
            if time.monotonic() > end:
                raise PageError(f"押せる部品が見つかりません：{selector} {text or ''}{self._in_front()}")
            self._close_notice()
            time.sleep(0.05)
        for number in range(1, count + 1):
            self.page.click_at(*place, count=number)

    def _close_notice(self) -> None:
        """名前を付けて保存する瞬間に一覧が読まれると、JupyterLabは「ディレクトリが見つかりません」と知らせることがある。

        Jupyter Serverが、一覧の途中で名前の変わったファイルを見失うため。保存は済んでいるので、
        利用者と同じように閉じて続ける。ほかの確認画面は、閉じずに失敗させる。
        """
        if any(text.startswith("ディレクトリが見つかりません") for text in self.texts(".jp-Dialog")):
            if place := self.page.evaluate(_PLACE % (json.dumps(".jp-Dialog button"), json.dumps("閉じる"))):
                self.page.click_at(*place)

    def _in_front(self) -> str:
        """押せないときの手がかり。前に出ている確認画面の文。"""
        shown = "／".join(self.texts(".jp-Dialog"))
        return f"（前に出ている画面：{shown}）" if shown else ""

    def new_from_launcher(self, label: str) -> None:
        """「＋」でランチャーを開き、カードを押す。"""
        self.click(".jp-FileBrowser-toolbar jp-button")
        self.click(f"{_FRONT} .jp-LauncherCard", label)

    def save_as(self, name: str) -> None:
        """Ctrl+Sで保存し、初めての保存で聞かれる名前を付ける。"""
        self.page.press("s", ctrl=True)
        self.page.wait("document.querySelector('.jp-Dialog input')", message="名前を聞く画面")
        self.click(".jp-Dialog input[type=text], .jp-Dialog input:not([type=checkbox])")
        self.page.press("a", ctrl=True)
        self.page.insert_text(name)
        self.click(".jp-Dialog button.jp-mod-accept")
        self.page.wait(
            f"((tab) => tab.textContent.trim() === {json.dumps(name)} && !tab.matches('.jp-mod-dirty'))"
            f"(document.querySelector('{_TAB}'))",
            message=f"{name} として保存が終わる",
        )
        # 一覧は10秒ごとに更新される。名前が変わってから更新のボタンを押し、待たずに確かめる
        self.click(".jp-FileBrowser-toolbar [data-jp-item-name=refresh] jp-button")
        self.page.wait(f"{_TEXTS % json.dumps(_FILES)}.includes({json.dumps(name)})", message=f"一覧に {name}")

    def save(self) -> None:
        """書き換えたファイルを、Ctrl+Sで上書き保存する。"""
        changed = f"document.querySelector('{_TAB}').matches('.jp-mod-dirty')"
        # 印は、文字より少し遅れて出る。待たずに保存すると、終わる前に「保存済み」とみなしてしまう
        self.page.wait(changed, message="書き換えた印が、タブに出る")
        self.page.press("s", ctrl=True)
        self.page.wait(f"!{changed}", message="上書き保存が終わる")

    def close_tab(self) -> None:
        name = self.texts(f"{_TAB} .lm-TabBar-tabLabel")[0]
        self.click(f"{_TAB} .lm-TabBar-tabCloseIcon")
        tabs = _TEXTS % json.dumps(".lm-DockPanel-tabBar .lm-TabBar-tabLabel")
        self.page.wait(f"!{tabs}.includes({json.dumps(name)})", message=f"{name} のタブが閉じる")

    def open_file(self, name: str) -> None:
        self.click(_FILES, name, count=2)

    def _type(self, editor: str, text: str) -> None:
        """開くと、カーソルは自動で入る。その前に入力すると失われるため、待ってから入力し、画面に出たことも確かめる。"""
        place = f"document.querySelector({json.dumps(f'{_FRONT} {editor} .cm-content')})"
        self.page.wait(f"{place} && {place} === document.activeElement", message="カーソルが入る")
        self.page.insert_text(text)
        first = json.dumps(text.splitlines()[0])
        self.page.wait(f"{place}.textContent.startsWith({first})", message="入力した文字が画面に出る")

    def write_text(self, text: str) -> None:
        self._type(".jp-FileEditor", text)

    def run_cell(self, code: str) -> list[str]:
        """セルに書いて Shift+Enter で実行し、出力を返す。"""
        self._type(".jp-Notebook.jp-mod-editMode .jp-Cell", code)
        # 準備が終わる前に実行すると、JupyterLabがカーネルをもう1つ起動し、結果が出ないことがある
        ready = f"document.querySelector('{_FRONT} .jp-Notebook-ExecutionIndicator').dataset.status === 'idle'"
        self.page.wait(ready, timeout=60, message="カーネルの準備")
        self.page.press("Enter", shift=True)
        try:
            return self.outputs(timeout=10)
        except PageError:
            # 開いた直後は、準備ができたと表示されていても、実行が届かないことがある。人と同じように、もう一度実行する
            self.click(f"{_FRONT} .jp-Cell .cm-content")
            self.page.press("Enter", shift=True)
            return self.outputs()

    def outputs(self, timeout: float = 60) -> list[str]:
        """計算の結果。初めての計算は、カーネルの起動から始まるため長めに待つ。"""
        selector = f"{_FRONT} .jp-OutputArea-output"
        self.page.wait(f"document.querySelector('{selector}')?.textContent.trim()", timeout=timeout, message="計算の結果")
        return self.texts(selector)
