"""T08：画面の幅、確認文の欠け、文字の見やすさ、キーボードだけの操作。"""

import json
import unittest
from pathlib import Path

from tests.e2e.screen import ROUTES, BrowserTest

AUDIT = (Path(__file__).parent / "audit.js").read_text(encoding="utf-8")

# （状態の準備、開く画面、押して開くもの）
STATES = [
    *(("initial", route, None) for route in ROUTES),
    ("chat_ready", "", None),
    ("chat_ready", "", "start-image"),
    ("chat_ready", "", "end-ai"),
    ("chat_ready", "ai/chat", None),
    ("image_busy", "", None),
    ("image_busy", "ai", "start-tts"),
    ("reserved", "", None),
    ("reserved", "ai/image", None),
    ("unsaved", "", "stop-pod"),
    ("unsaved", "files", None),
    ("unsaved", "ai/image", None),
    ("not_installed", "ai", None),
    ("vram_error", "", None),
    ("vram_error", "ai/chat", None),
    ("start_error", "logs", None),
    ("monitor_lost", "", None),
    ("monitor_lost", "files", None),
    ("idle_notice", "", None),
    ("idle_notice", "settings", "reset-demo"),
    ("pod_unconfirmed", "", None),
    ("pod_stopped", "", None),
    ("initial", "", "tools"),
]


class StateTest(BrowserTest):
    def show(self, preset: str, route: str, action: str | None) -> None:
        screen = self.screen
        ready = screen.page.evaluate(
            "fetch('api/demo/prepare', { method: 'POST', headers: { 'Content-Type': 'application/json' },"
            f" body: {json.dumps(json.dumps({'preset': preset}))} }}).then((response) => response.ok)"
        )
        self.assertTrue(ready)
        screen.page.goto("about:blank")
        screen.open(route)
        if action:
            screen.act(action)
            screen.page.wait("document.querySelector('dialog[open], #tools')")

    def audit(self, check: str) -> list[str]:
        return self.screen.page.evaluate(f"(() => {{ {AUDIT}; return {check}(); }})()")


class T08Pc(StateTest):
    size = (1366, 768, False)

    def test_nothing_is_cut_off(self) -> None:
        """T08：1,366px幅で、全画面・障害・確認画面のはみ出しや欠けがない"""
        width, height, mobile = self.size
        self.screen.page.viewport(width, height, mobile=mobile)
        for state in STATES:
            with self.subTest(state=state):
                self.show(*state)
                self.assertEqual(self.audit("layout"), [])

    def test_end_ai_and_stop_pod_are_distinct(self) -> None:
        """T08：「AIを終了」と「Podを停止」が離れていて、対象と料金への影響が書かれている"""
        width, height, mobile = self.size
        screen = self.screen
        screen.page.viewport(width, height, mobile=mobile)
        self.show("chat_ready", "", None)
        boxes = screen.page.evaluate(
            "['end-ai', 'stop-pod'].map((name) => {"
            " const el = document.querySelector(`[data-act=\"${name}\"]`);"
            " const box = el.getBoundingClientRect(); const style = getComputedStyle(el);"
            " return { left: box.left, right: box.right, top: box.top, bottom: box.bottom,"
            " look: `${style.backgroundColor} ${style.color}`, text: el.innerText.trim() }; })"
        )
        end, stop = boxes
        self.assertEqual((end["text"], stop["text"]), ("AIを終了", "Podの停止を試す"))
        self.assertNotEqual(end["look"], stop["look"])
        gap = max(
            stop["left"] - end["right"],
            end["left"] - stop["right"],
            stop["top"] - end["bottom"],
            end["top"] - stop["bottom"],
        )
        self.assertGreater(gap, 40)
        self.assertIn("終了しても、Podは稼働したままです。利用料金は続きます。", screen.text(".now-end"))
        self.assertIn("Podを停止 料金の加算を止めます。", screen.text(".billing-stop"))

        screen.act("end-ai")
        dialog = screen.text("dialog")
        self.assertIn("「会話・画像認識」を終了しますか？", dialog)
        self.assertIn("Podは稼働中のままです。利用料金は続きます。", dialog)
        screen.button("戻る")
        screen.gone("dialog")
        screen.act("stop-pod")
        dialog = screen.text("dialog")
        self.assertIn("Podを停止しますか？（模擬）", dialog)
        self.assertIn("料金の加算が止まります", dialog)


class T08Phone(T08Pc):
    size = (390, 844, True)

    def test_nothing_is_cut_off(self) -> None:
        """T08：390px幅で、全画面・障害・確認画面のはみ出しや欠けがない"""
        super().test_nothing_is_cut_off()

    def test_end_ai_and_stop_pod_are_distinct(self) -> None:
        """T08：390px幅でも「AIを終了」と「Podを停止」を見分けられる"""
        super().test_end_ai_and_stop_pod_are_distinct()

    def test_status_and_stop_on_the_phone(self) -> None:
        """T08：390px幅で状態を確認し、Podの模擬停止まで行える"""
        screen = self.screen
        width, height, mobile = self.size
        screen.page.viewport(width, height, mobile=mobile)
        self.show("unsaved", "", None)
        self.assertIn("稼働中", screen.text(".status-pod"))
        self.assertIn("課金 継続中", screen.text(".billing-lamp"))
        screen.act("stop-pod")
        screen.click("dialog .checkbox")
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")
        self.assertIn("加算 停止", screen.text(".billing-lamp"))


class T08Contrast(StateTest):
    def test_text_contrast(self) -> None:
        """T08：明るい配色・暗い配色とも、文字と背景の明暗差がWCAG AA以上"""
        for scheme in ("light", "dark"):
            self.screen.page.color_scheme(scheme)
            for state in STATES:
                with self.subTest(scheme=scheme, state=state):
                    self.show(*state)
                    self.assertEqual(self.audit("contrast"), [])


class T08Keyboard(StateTest):
    @property
    def focused(self) -> str:
        return self.screen.page.evaluate(
            "(() => { const el = document.activeElement;"
            " return el.dataset.act ?? el.id ?? el.tagName; })()"
        )

    def tab_to(self, action: str, *, back: bool = False) -> None:
        """Tabキーだけで目的の部品まで移動する。途中のどこでも、選んでいる場所が見えること。"""
        page = self.screen.page
        for _ in range(80):
            if self.focused == action:
                return
            page.press("Tab", shift=back)
            visible = page.evaluate(
                "(() => { let el = document.activeElement; if (el === document.body) return true;"
                " const marks = [el, el.nextElementSibling, el.closest('label')].filter(Boolean);"
                " return marks.some((m) => { const s = getComputedStyle(m);"
                " return (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2) || s.boxShadow !== 'none'; }); })()"
            )
            self.assertTrue(visible, f"選んでいる場所が見えません：{self.focused}")
        self.fail(f"Tabキーで {action} まで移動できません")

    def test_switch_by_keyboard(self) -> None:
        """T08：キーボードだけで、切替の確認画面を開き、戻り、実行できる"""
        screen, page = self.screen, self.screen.page
        self.show("chat_ready", "", None)
        self.tab_to("start-image")
        page.press("Enter")
        page.wait("document.querySelector('dialog[open]')")
        self.assertEqual(self.focused, "dialog-back")
        # Tabキーを押し続けても、確認画面の外の部品へは移らない
        for _ in range(6):
            page.press("Tab")
            self.assertTrue(
                page.evaluate(
                    "document.activeElement === document.body || Boolean(document.activeElement.closest('dialog'))"
                )
            )
        page.press("Escape")
        screen.gone("dialog")
        self.assertEqual(self.focused, "start-image")
        self.assertIn("利用可能", screen.text(".status-ai"))

        page.press(" ")
        page.wait("document.querySelector('dialog[open]')")
        page.press("Enter")  # 最初に選ばれているのは「戻る」
        screen.gone("dialog")
        self.assertIsNone(screen.state["operation"])

        page.press("Enter")
        page.wait("document.querySelector('dialog[open]')")
        self.tab_to("confirm-switch")
        page.press("Enter")
        screen.see("「画像生成・編集」へ切り替えています")
        screen.see("画像生成画面を開く", timeout=25)

    def test_stop_by_keyboard(self) -> None:
        """T08：キーボードだけで、未保存を確認してPodの模擬停止まで行える"""
        screen, page = self.screen, self.screen.page
        self.show("unsaved", "", None)
        self.tab_to("stop-pod")
        page.press("Enter")
        page.wait("document.querySelector('dialog[open]')")
        for _ in range(10):
            page.press("Tab")
            if page.evaluate("document.activeElement.type === 'checkbox'"):
                break
        page.press(" ")
        self.tab_to("confirm-stop")
        page.press("Enter")
        screen.see("Podは停止済みです")

    def test_choices_and_tabs_by_arrow_keys(self) -> None:
        """T08：選択肢と試験ツールのタブを、矢印キーで切り替えられる"""
        screen, page = self.screen, self.screen.page
        screen.open("ai/image")
        page.evaluate("document.querySelector('input[name=\"image-mode\"]:checked').focus()")
        page.press("ArrowRight")
        screen.see("編集の指示")
        screen.tools()
        page.evaluate("document.getElementById('tab-operate').focus()")
        page.press("ArrowRight")
        screen.see("選ぶと、デモを初期化してからその状態を作ります")
        self.assertEqual(self.focused, "tab-states")


if __name__ == "__main__":
    unittest.main()
