"""合格条件 T13〜T15：画面の配色を、実際のChromeで確かめる。"""

import json
import re
import shutil
import unittest
from pathlib import Path
from typing import Any

from runpod_manager.core.forms import FORMS
from tests.e2e.screen import ROUTES, AppServer
from tests.e2e.test_acceptance import FileTest
from tests.e2e.test_layout import STATES, StateTest

NAMES = {"auto": "自動", "light": "ライト", "dark": "ダーク"}

# 背景として見えている色の明るさ。0が黒、255が白
_BRIGHTNESS = """
[...document.querySelectorAll('body, .nav, .status, .card, .ai-row, textarea, input[type="text"]')]
  .filter((el) => el.checkVisibility())
  .map((el) => getComputedStyle(el).backgroundColor.match(/[\\d.]+/g).map(Number))
  .filter((color) => color.length < 4 || color[3] > 0.9)
  .map(([r, g, b]) => Math.round((r + g + b) / 3))
"""


class ThemeTest(FileTest):
    def assert_look(self, look: str, message: str = "") -> None:
        """画面の全体が、明るい（light）か暗い（dark）配色になっている。"""
        levels = self.screen.page.evaluate(_BRIGHTNESS)
        self.assertGreaterEqual(len(levels), 3)
        if look == "dark":
            self.assertLess(max(levels), 80, message)
        else:
            self.assertGreater(min(levels), 200, message)
        # 標準の入力欄やスクロールバーも、同じ配色で描かれる
        scheme = self.screen.page.evaluate(
            "(() => { const probe = document.createElement('div'); probe.style.color = 'light-dark(red, blue)';"
            " document.body.append(probe); const { color } = getComputedStyle(probe); probe.remove(); return color; })()"
        )
        self.assertEqual(scheme, "rgb(0, 0, 255)" if look == "dark" else "rgb(255, 0, 0)")

    def assert_choice(self, theme: str) -> None:
        """上の帯のボタン、開いたメニュー、「設定」の3か所が、同じ選択を示している。"""
        screen = self.screen
        self.assertEqual(screen.text('[data-act="theme"]'), f"配色：{NAMES[theme]}")
        screen.act("theme")
        self.assertEqual(self.chosen("theme-menu"), theme)
        screen.page.press("Escape")
        screen.page.wait("!document.querySelector('.theme-menu').matches(':popover-open')")
        self.assertEqual(self.chosen("theme"), theme)

    def chosen(self, name: str) -> str:
        return self.screen.page.evaluate(
            f"document.querySelector('input[name=\"{name}\"]:checked').value"
        )

    def restart(self, settings: Path) -> None:
        """管理画面のサーバーを終了し、同じ番号で起動し直す。"""
        self.screen.page.goto("about:blank")
        self.server.stop()
        type(self).server = AppServer(self.server.port, settings)

    @property
    def saved(self) -> dict[str, str]:
        """このPCに残っているファイルの、すべての中身。"""
        folder = self.server.settings
        return {p.name: p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()}


# --- T13：選んだ配色が、どこでも、次の起動でも同じになる ------------------------


class T13Theme(ThemeTest):
    def test_fixed_and_automatic(self) -> None:
        """T13：ライトとダークは端末の設定にかかわらず固定。追従は「自動」だけ。メニューと設定も一致する"""
        screen, page = self.screen, self.screen.page
        screen.open("settings")
        for device in ("light", "dark", "light"):
            page.color_scheme(device)
            self.assert_look(device, "はじめは自動で、端末に合わせる")
        self.assert_choice("auto")

        screen.theme("dark")
        self.assert_choice("dark")
        for device in ("light", "dark", "light"):
            page.color_scheme(device)
            self.assert_look("dark", f"端末が{device}でも暗いまま")

        # 「設定」から選んでも、上の帯に反映される
        screen.choose("theme", "light")
        self.assert_choice("light")
        for device in ("dark", "light", "dark"):
            page.color_scheme(device)
            self.assert_look("light", f"端末が{device}でも明るいまま")

        screen.choose("theme", "auto")
        self.assert_choice("auto")
        for device in ("dark", "light"):
            page.color_scheme(device)
            self.assert_look(device, "自動に戻すと、また端末に合わせる")
        self.assertEqual(
            screen.sent("appearance"), [{"theme": "dark"}, {"theme": "light"}, {"theme": "auto"}]
        )

    def test_automatic_is_explained(self) -> None:
        """レビュー3：「設定」の「自動」に、端末の何に合わせるのかと、端末側で変えたときの動きを書く"""
        self.screen.open("settings")
        self.assertEqual(
            self.screen.text('.pill:has(input[name="theme"][value="auto"]) .pill-note'),
            "端末のライト／ダーク設定に合わせます。端末側で配色を変えると、この画面も切り替わります。",
        )

    def test_every_page_changes_without_reloading(self) -> None:
        """T13：再読み込みなしで全画面が切り替わる。添付や生成結果の画像の色は変えない"""
        screen, page = self.screen, self.screen.page
        self.server.post("demo/prepare", preset="unsaved")
        page.evaluate("window.sameTab = true")
        page.color_scheme("light")
        for theme in ("dark", "light"):
            screen.theme(theme)
            for route in ROUTES:
                with self.subTest(theme=theme, page=ROUTES[route]):
                    screen.open(route)
                    self.assert_look(theme)
                    filters = page.evaluate(
                        "[...document.querySelectorAll('html, body, #app, main, img')]"
                        ".map((el) => getComputedStyle(el)).map((s) => `${s.filter} ${s.mixBlendMode} ${s.opacity}`)"
                    )
                    self.assertEqual(set(filters), {"none normal 1"})
        self.assertTrue(page.evaluate("window.sameTab"))

    def test_kept_after_reload_and_restart(self) -> None:
        """T13：再読み込みとサーバーの再起動のあとも同じ配色で、最初の1コマから選んだ明るさで表示する"""
        screen, page = self.screen, self.screen.page
        page.color_scheme("light")
        screen.theme("dark")
        # 画面が最初に描かれる時点の色を記録する
        page.call(
            "Page.addScriptToEvaluateOnNewDocument",
            source="window.first = new Promise((done) => requestAnimationFrame(() => done("
            "[document.documentElement.dataset.theme, getComputedStyle(document.body).backgroundColor])));",
        )
        screen.reload()
        self.assert_first_frame()
        screen.open("settings")
        self.assert_choice("dark")

        kept = shutil.copytree(self.server.settings, self.folder / "保存された配色")
        self.restart(kept)
        screen.open("settings")
        self.assert_first_frame()
        self.assert_choice("dark")
        self.assert_look("dark")

        # ほかのPCのように、保存した内容がない状態からは「自動」で始まる
        empty = self.folder / "はじめて使う場所"
        self.restart(empty)
        screen.open("settings")
        self.assert_choice("auto")
        self.assertFalse(empty.exists(), "選ぶ前から、保存先を作っています")

    def assert_first_frame(self) -> None:
        theme, color = self.screen.page.evaluate("window.first")
        self.assertEqual(theme, "dark")
        self.assertLess(max(int(part) for part in re.findall(r"\d+", color)[:3]), 80, color)

    def test_when_the_choice_cannot_be_saved(self) -> None:
        """T13：保存できないときは、起動中だけ反映し、次回へ引き継げないことを知らせる"""
        screen, page = self.screen, self.screen.page
        blocked = self.folder / "フォルダーではないもの"
        blocked.write_text("", encoding="utf-8")
        self.restart(blocked)
        page.color_scheme("light")
        screen.open("settings")
        screen.choose("theme", "dark")
        self.assert_look("dark")
        warning = "次回の起動には引き継げません"
        screen.see(warning, ".toasts")
        screen.see(warning, '[aria-labelledby="appearance-title"]')
        screen.act("theme")
        self.assertIn(warning, screen.text(".theme-menu"))
        page.press("Escape")
        screen.reload()
        self.assert_look("dark", "起動している間は、再読み込みしても選んだ配色")

    def test_choice_while_the_server_is_down(self) -> None:
        """T13：サーバーと切れている間も選べる。つながると保存し直す"""
        screen, page = self.screen, self.screen.page
        page.color_scheme("light")
        settings = self.folder / "切れている間の選択"
        self.restart(settings)
        screen.open("settings")
        self.server.stop()
        screen.see("管理画面サーバーに接続できません")
        screen.act("theme")
        screen.click('.theme-menu input[value="dark"]')
        self.assert_look("dark")
        screen.see("この画面を開いている間だけ反映します", ".toasts")
        self.assertFalse(settings.exists())
        type(self).server = AppServer(self.server.port, settings)
        screen.gone(".banner-error")
        page.wait("fetch('api/state').then((r) => r.json()).then((s) => s.appearance.theme === 'dark')")
        self.assert_look("dark")
        self.assertEqual(self.saved, {"appearance.json": '{"theme": "dark"}\n'})
        # 切れている間の通信エラーだけは、起きて当然なので除く
        page.events[:] = [e for e in page.events if "ERR_CONNECTION_REFUSED" not in json.dumps(e)]

    def test_menu_by_keyboard(self) -> None:
        """T13：キーボードだけで、上の帯のメニューを開き、矢印キーで選び、閉じられる"""
        screen, page = self.screen, self.screen.page
        page.color_scheme("light")
        page.evaluate("document.querySelector('[data-act=\"theme\"]').focus()")
        page.press("Enter")
        page.wait("document.activeElement.name === 'theme-menu'")
        self.assertEqual(self.chosen("theme-menu"), "auto")
        page.press("ArrowDown")
        page.press("ArrowDown")
        page.wait("document.documentElement.dataset.theme === 'dark'")
        self.assertTrue(page.evaluate("document.querySelector('.theme-menu').matches(':popover-open')"))
        page.press("Escape")
        page.wait("!document.querySelector('.theme-menu').matches(':popover-open')")
        self.assertEqual(page.evaluate("document.activeElement.dataset.act"), "theme")
        self.assert_look("dark")
        self.assertEqual(screen.text('[data-act="theme"]'), "配色：ダーク")


# --- T14：幅と配色のどの組み合わせでも読めて、操作部を見分けられる ------------------


# 入力欄を通さずに、確かめたい状態を作る。誤りは「実行しようとした」あとの表示にする
_FILL = """
(async (formId, mode, detail, values, tried) => {
  const [forms, { store, update }] = await Promise.all([import('/js/forms.js'), import('/js/store.js')]);
  if (mode) forms.setValue(formId, 'mode', mode);
  for (const [key, raw] of Object.entries(values)) forms.setValue(formId, key, raw);
  forms.setDetail(forms.serviceOf(formId), detail);
  update((s) => { s.ui.forms[formId].tried = tried; });
  await new Promise((resolve) => setTimeout(resolve, 60));
  for (const part of document.querySelectorAll('#main details')) part.open = true;
})(%s)
"""

LONG = "説明の長い文章。" * 12
PICTURE = {"name": "とても長い名前の写真ファイル（2026年12月に撮影した湖と山並みの風景・修正前）.png", "size": 123456}

# （状態の準備、入力の種類、詳細か、変える値、誤りを示すか）
FILLED: list[tuple[str, str, bool, dict[str, Any], bool]] = [
    ("chat_ready", "chat", True, {"message": LONG, "system": "短く答える", "temperature": "0.3"}, False),
    ("chat_ready", "chat", False, {"top_k": "0", "max_tokens": "8000"}, False),
    ("initial", "tts", True, {}, False),
    (
        "initial",
        "tts",
        True,
        {"text": LONG, "voice_source": "caption", "speed": "9", "steps": "", "seed": "1234"},
        True,
    ),
    ("initial", "tts", False, {"voice_source": "caption", "speed": "9"}, True),
    ("initial", "tts", True, {"voice_source": "reference", "style_text": "静かに"}, True),
    ("unsaved", "image_new", True, {"prompt": LONG, "width": "1024", "cfg": "2.5"}, False),
    ("image_busy", "image_new", False, {"steps": "60"}, False),
    ("initial", "image_edit", True, {"size": "custom", "seed": "2147483647"}, True),
    ("initial", "music", True, {"duration": "600", "bpm": "300", "key": "F# minor"}, True),
    ("initial", "score", True, {"content": "melody", "output": "midi"}, False),
    ("monitor_lost", "chat", True, {"temperature": "1.55"}, True),
    ("idle_notice", "music", True, {"lyrics": LONG}, False),
]


class T14Pc(StateTest):
    size = (1366, 768, False)
    themes: tuple[str, ...] = ("light", "dark")
    checks: tuple[str, ...] = ("layout", "contrast", "controls")

    def test_detail_pages(self) -> None:
        """T14：1,366px幅の明暗で、詳細画面・説明・誤りの表示に、欠け・はみ出し・見分けにくい部品がない"""
        self.check_filled()

    def test_menu_and_dialogs(self) -> None:
        """T14：1,366px幅の明暗で、配色のメニュー、停止確認、監視切断、未保存の警告を読める"""
        self.check_states()

    def set_up(self, theme: str) -> None:
        width, height, mobile = self.size
        self.screen.page.viewport(width, height, mobile=mobile)
        # 端末の設定とは逆の配色に固定する。端末側の色が混ざれば、ここで見つかる
        self.screen.page.color_scheme("light" if theme == "dark" else "dark")
        self.server.post("appearance", theme=theme)

    def check_all(self) -> None:
        for check in self.checks:
            self.assertEqual(self.audit(check), [], check)

    def check_filled(self) -> None:
        for theme in self.themes:
            self.set_up(theme)
            for preset, form_id, detail, values, tried in FILLED:
                about = {"theme": theme, "size": self.size, "form": form_id, "detail": detail}
                with self.subTest(**about, values=str(values)[:80]):
                    service = FORMS[form_id].service
                    self.show(preset, f"ai/{service}", None)
                    mode = form_id.removeprefix("image_") if service == "image" else None
                    given = [form_id, mode, detail, values, tried]
                    self.screen.page.evaluate(
                        _FILL % json.dumps(given, ensure_ascii=False).removeprefix("[").removesuffix("]")
                    )
                    self.assertEqual(self.screen.exists(".detail"), detail)
                    self.assertEqual(self.screen.exists(".problems"), tried)
                    self.check_all()

    def check_states(self) -> None:
        for theme in self.themes:
            self.set_up(theme)
            for state in (
                ("initial", "settings", None),
                ("initial", "", "theme"),
                ("unsaved", "", "stop-pod"),
                ("unsaved", "ai/image", None),
                ("chat_ready", "ai/chat", "end-ai"),
                ("monitor_lost", "", None),
                ("monitor_lost", "ai/chat", None),
            ):
                with self.subTest(theme=theme, size=self.size, state=state):
                    self.show(*state)
                    self.check_all()

    def show(self, preset: str, route: str, action: str | None) -> None:
        if action != "theme":
            super().show(preset, route, action)
            return
        super().show(preset, route, None)
        self.screen.act("theme")
        self.screen.page.wait("document.querySelector('.theme-menu').matches(':popover-open')")


class T14Phone(T14Pc):
    size = (390, 844, True)

    def test_detail_pages(self) -> None:
        """T14：390px幅の明暗で、詳細画面・説明・誤りの表示に、欠け・はみ出し・見分けにくい部品がない"""
        super().test_detail_pages()

    def test_menu_and_dialogs(self) -> None:
        """T14：390px幅の明暗で、配色のメニュー、停止確認、監視切断、未保存の警告を読める"""
        super().test_menu_and_dialogs()


class T14Between(T14Pc):
    # 配色は幅で変わらないので、配置だけを調べる
    themes = ("light",)
    checks = ("layout",)
    sizes = ((768, 1024, False), (1024, 768, False), (1920, 1080, False))

    def test_detail_pages(self) -> None:
        """T14：幅768・1,024・1,920pxでも、詳細画面・説明・誤りの表示に、欠けやはみ出しがない"""
        for self.size in self.sizes:
            self.check_filled()

    def test_menu_and_dialogs(self) -> None:
        """T14：幅768・1,024・1,920pxでも、配色のメニュー、停止確認、監視切断、未保存の警告に欠けがない"""
        for self.size in self.sizes:
            self.check_states()

    def test_form_gets_the_room(self) -> None:
        """T14：詳細画面では入力欄を結果より広くし、長い設定の途中でも、結果と実行ボタンが見える"""
        screen, page = self.screen, self.screen.page
        for self.size in ((1024, 768, False), (1366, 768, False), (1920, 1080, False)):
            with self.subTest(size=self.size):
                self.set_up("light")
                self.show("unsaved", "ai/image", None)
                screen.view("image", "detail")
                page.evaluate("document.querySelector('#image-steps').scrollIntoView({ block: 'center' })")
                form, results, title, button = page.evaluate(
                    "['.workbench > :first-child', '.workbench > :last-child', '#result-title',"
                    " '[data-act=\"submit-image\"]'].map((selector) => {"
                    " const box = document.querySelector(selector).getBoundingClientRect();"
                    " return { width: box.width, top: box.top, bottom: box.bottom }; })"
                )
                self.assertGreater(form["width"], results["width"] * 1.3)
                for box in (title, button):
                    self.assertGreaterEqual(box["top"], 0)
                    self.assertLessEqual(box["bottom"], self.size[1])


class T14Controls(T14Pc):
    def test_detail_pages(self) -> None:
        """T14：第1回からの全画面・障害・確認画面でも、固定した明暗で文字と操作部を見分けられる"""
        for theme in ("light", "dark"):
            self.set_up(theme)
            for state in STATES:
                with self.subTest(theme=theme, state=state):
                    self.show(*state)
                    self.check_all()

    def test_menu_and_dialogs(self) -> None:
        """T14：明暗のどちらでも、「終了」「停止」「課金」「不明」「未保存」を、色だけでなく文字で示す"""
        for theme in ("light", "dark"):
            self.set_up(theme)
            for preset, route, words in (
                ("chat_ready", "", ("AIを終了", "Podの停止を試す", "Podを停止", "課金 継続中")),
                ("monitor_lost", "", ("状態不明", "課金 継続の可能性", "不明")),
                ("unsaved", "files", ("未保存",)),
                ("pod_unconfirmed", "", ("課金 継続の可能性",)),
                ("pod_stopped", "", ("停止済み", "加算 停止")),
            ):
                with self.subTest(theme=theme, preset=preset):
                    self.show(preset, route, None)
                    shown = self.screen.text()
                    for word in words:
                        self.assertIn(word, shown)


# --- T15：作業中に配色を変えても、色のほかは何も変わらない -------------------------


class T15WhileWorking(ThemeTest):
    def frozen(self) -> dict[str, Any]:
        """配色のほかの状態。見るたびに変わる番号と時刻は除く。"""
        state = self.screen.state
        for key in ("sequence", "now", "appearance", "metrics"):
            del state[key]
        del state["pod"]["confirmed_at"]
        return state

    def test_notice_and_billing(self) -> None:
        """T15：停止予告中に配色を変えても、残り時間・料金・停止の条件・ログは変わらず、操作にも数えない"""
        screen, page = self.screen, self.screen.page
        self.server.post("demo/prepare", preset="idle_notice")
        screen.see("まもなくPodを停止します")
        before = self.frozen()
        self.assertEqual(before["idle"]["seconds_to_stop"], 120)
        self.assertEqual(before["idle"]["phase"], "notice")
        # 上の帯と「設定」のどちらから変えても同じ
        for theme in ("dark", "light", "dark"):
            screen.theme(theme)
            self.assertEqual(self.frozen(), before)
        screen.open("settings")
        for theme in ("auto", "dark"):
            screen.choose("theme", theme)
            page.wait(f"fetch('api/state').then((r) => r.json()).then((s) => s.appearance.theme === '{theme}')")
            self.assertEqual(self.frozen(), before)
        self.assertEqual(screen.sent("activity"), [], "配色の変更を、利用者の操作として数えています")
        # 予告は生きていて、時間がくれば模擬停止する
        self.server.post("demo/advance", seconds=121)
        screen.see("停止済み", ".status-pod")

    def test_inputs_and_running_job(self) -> None:
        """T15：入力中・処理中に配色を変えても、文章・カーソル・添付・プレビュー・進み具合・結果が残る"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        screen.open("ai/chat")
        photo = self.make_file("質問の画像.png", "images/landscape_2.png")
        page.set_files("#chat-images", [photo])
        screen.type("#chat-message", "この画像を説明してください。")
        screen.view("chat", "detail")
        screen.fill("#chat-temperature", "0.4")
        page.wait("document.querySelector('.attachments img')?.naturalWidth > 0")
        page.evaluate(
            "window.parts = ['#chat-message', '.attachments img', '#chat-temperature']"
            ".map((selector) => document.querySelector(selector));"
            " parts[0].focus(); parts[0].setSelectionRange(3, 5); null"
        )
        for theme in ("dark", "light", "dark"):
            page.evaluate(f"import('/js/theme.js').then((theme) => theme.chooseTheme('{theme}'))")
            self.assert_look(theme)
            state = page.evaluate(
                "[parts.every((el) => el.isConnected), parts[0].value, parts[0].selectionStart, parts[0].selectionEnd,"
                " document.activeElement === parts[0], parts[1].complete && parts[1].naturalWidth > 0, parts[2].value]"
            )
            self.assertEqual(state, [True, "この画像を説明してください。", 3, 5, True, True, "0.4"])

        # 返答を書いている途中
        self.server.post("demo/hold", target="jobs", held=True)
        page.press("Enter", ctrl=True)
        screen.see("会話AI デモ結果", ".messages")
        [job] = [j for j in screen.state["jobs"] if j["status"] == "running"]
        for theme in ("light", "dark"):
            screen.theme(theme)
            [now] = [j for j in screen.state["jobs"] if j["status"] == "running"]
            self.assertEqual((now["id"], now["settings"]), (job["id"], job["settings"]))
            self.assertGreaterEqual(now["progress"], job["progress"])
        screen.finish_jobs()
        screen.see("定型文です。", ".messages")
        self.assertIn(photo.name, screen.text(".messages"))

        # 結果の再生中でも、同じ部品のまま
        self.server.post("demo/prepare", preset="unsaved")
        screen.open("ai/image")
        page.wait("document.querySelector('.results img')?.naturalWidth > 0")
        page.evaluate("window.picture = document.querySelector('.results img'); null")
        screen.theme("light")
        self.assertTrue(page.evaluate("picture === document.querySelector('.results img') && picture.complete"))
        self.assertEqual(len(screen.state["unsaved"]), 1)

    def test_unsaved_settings(self) -> None:
        """T15：保存していない料金と停止の設定は、配色を変えても消えず、勝手に保存もされない"""
        screen = self.screen
        screen.open("settings")
        screen.fill("#setting-rate", "0.75")
        screen.act("idle-enabled")
        screen.fill("#setting-idle_minutes", "20")
        before = screen.state["settings"]
        screen.choose("theme", "dark")
        screen.theme("light")
        for selector, value in (("#setting-rate", "0.75"), ("#setting-idle_minutes", "20")):
            self.assertEqual(
                screen.page.evaluate(f"document.querySelector('{selector}').value"), value
            )
        self.assertIn("保存していない変更があります。", screen.text(".settings"))
        self.assertEqual(screen.state["settings"], before)
        self.assertEqual(screen.sent("settings"), [])
        screen.act("save-settings")
        screen.see("設定を保存しました。", ".toasts")
        self.assertEqual(screen.state["settings"]["rate"], "0.75")
        self.assertEqual(screen.state["appearance"]["theme"], "light")

    def test_only_the_choice_is_written(self) -> None:
        """T15：このPCに残るのは配色の選択だけで、文章・ファイル名・設定はどこにも書かない"""
        screen, page = self.screen, self.screen.page
        secret = "ひみつの相談です"
        screen.ready("tts")
        screen.open("ai/tts")
        screen.type("#tts-text", secret)
        screen.view("tts", "detail")
        screen.choose("tts-voice_source", "reference")
        voice = self.make_file("家族の声.wav", "audio/voice_low.wav")
        page.set_files("#tts-voice_file", [voice])
        screen.type("#tts-style_text", f"{secret}を、静かに")
        screen.theme("dark")
        screen.act("submit-tts")
        screen.finish_jobs()
        screen.theme("light")
        self.assertEqual(self.saved, {"appearance.json": '{"theme": "light"}\n'})
        self.assertEqual({tuple(body) for body in screen.sent("appearance")}, {("theme",)})
        # ログと、サーバーを起動したウィンドウの表示にも、文章を残さない
        told = json.dumps(screen.logs, ensure_ascii=False) + "\n".join(self.server.output)
        self.assertNotIn(secret, told)
        # ブラウザー側にも何も残さない
        left = page.evaluate(
            "indexedDB.databases().then((list) =>"
            " [localStorage.length, sessionStorage.length, document.cookie, list.length])"
        )
        self.assertEqual(left, [0, 0, "", 0])


if __name__ == "__main__":
    unittest.main()
