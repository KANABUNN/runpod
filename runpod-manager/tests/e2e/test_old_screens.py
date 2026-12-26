"""更新や初期化の前に表示した画面から操作したときの動きを、実際のChromeで確かめる。

定期通信を止めて（`Screen.freeze`）古い表示を残し、その間に、ほかの画面で会話や初期化が進んだことにする。
"""

import json
import time
import unittest
from typing import Any

from tests.e2e.test_saving import HOLD_PICKER, PlaceTest, SavingTest
from tests.support import evacuation_request, stop_request

CHANGED = (
    "会話履歴が更新されました。内容を確認して、必要ならもう一度「保存不要にする」を選んでください。"
)
RESET = (
    "管理画面が最初の状態に戻ったため、この操作は行いませんでした。"
    "いまの内容を確認して、必要ならもう一度操作してください。"
)


class OldScreen(SavingTest):
    def setUp(self) -> None:
        super().setUp()
        self.screen.ready("chat")
        self.talk("最初の質問")
        [self.history] = self.screen.state["unsaved"]

    def another_demo(self) -> dict[str, Any]:
        """ほかの画面でデモを初期化し、同じ番号と版の会話履歴が、新しくできたことにする。"""
        self.server.post("demo/reset")
        self.server.post("ai/start", service="chat")
        self.server.post("demo/advance", seconds=12)
        state = self.talk_elsewhere("別のデモの質問")
        self.assertEqual(state["unsaved"], [self.history])
        return state

    def show_size(self, selector: str) -> None:
        """会話履歴のサイズが出ている場所を決める。更新されると、ここの表示が変わる。"""
        self.size = selector
        self.old = self.screen.text(selector)
        self.assertRegex(self.old, r"^\d+ バイト$")

    def wait_for_update(self) -> None:
        """画面の会話履歴が、新しい版の表示に変わるまで待つ。"""
        old = json.dumps(self.old, ensure_ascii=False)
        self.screen.page.wait(
            f"![{old}, undefined].includes(document.querySelector('{self.size}')?.innerText)",
            message="新しい版の表示に変わる",
        )

    def watch_activity(self) -> None:
        """自動停止を有効にする。すると、押したことを知らせる通信が飛び、その応答でも一覧が新しくなる。"""
        rules = {"idle_enabled": True, "idle_minutes": 15, "notice_minutes": 2, "extend_minutes": 30}
        self.screen.caught_up(self.server.post("settings", rate="0.60", **rules)["state"])


class OldFilesList(OldScreen):
    """第1版を出したままの「ファイル」画面で、「保存不要にする」を押す。"""

    def setUp(self) -> None:
        super().setUp()
        self.screen.open("files")
        self.show_size(".files tbody td.num")
        self.screen.stop_clock()

    def press(self, **options: Any) -> None:
        self.screen.act("toggle-needed", **options)
        self.screen.settle()

    @property
    def versions_sent(self) -> list[int | None]:
        return [request.get("version") for request in self.screen.sent("files/evacuation")]

    def assert_refused(self, reason: str) -> None:
        """理由を知らせ、一覧を新しくし、警告と自動停止の保留を続けている。"""
        self.assertIn(reason, self.screen.text(".toasts"))
        self.assertEqual(self.screen.texts(".files .badge")[:1], ["未保存"])
        self.assertTrue(self.screen.exists(".nav-count-files"))
        self.assertEqual(self.holds(), ["unsaved"])

    def test_choice_on_an_old_list(self) -> None:
        """保存12：古い一覧で「保存不要にする」を押すと断り、一覧を新しくして守り続ける。送り直すのは、確かめて選び直したときだけ"""
        screen = self.screen
        screen.freeze()
        self.talk_elsewhere("次の質問")
        self.assertEqual(screen.text(self.size), self.old)
        self.press()
        self.assert_refused(CHANGED)
        self.wait_for_update()
        self.assertEqual(self.versions_sent, [1])
        # 続けて押したものも、新しい表示に気付く前の選択とみなす
        self.press()
        self.assert_refused(CHANGED)
        self.assertEqual(self.versions_sent, [1, 1])
        screen.expect_refusals(2)

        screen.pass_time(1000)
        self.press()
        self.assertEqual(self.versions_sent, [1, 1, 2])
        self.assertEqual(screen.texts(".files .badge")[:1], ["保存不要"])
        self.assertEqual(self.holds(), [])

    def test_list_changes_while_pressing(self) -> None:
        """保存12：ボタンを押している間に一覧が新しくなっても、離した時の表示ではなく、見ていた版への選択として扱う"""
        screen = self.screen
        self.watch_activity()
        screen.freeze()
        self.talk_elsewhere("次の質問")
        self.assertEqual(screen.text(self.size), self.old)
        # 押したことの通信（activity）の応答で、離す前に第2版の表示へ変わる
        self.press(held=self.wait_for_update)
        self.assertEqual(len(screen.sent("activity")), 1)
        self.assert_refused(CHANGED)
        self.assertEqual(self.versions_sent, [1])
        screen.expect_refusals(1)

    def test_list_changed_just_before_pressing(self) -> None:
        """保存12：一覧が新しくなって1秒たたないうちに押したものは、変わる前を見て選んだものとして断る"""
        screen = self.screen
        self.talk("次の質問")
        self.wait_for_update()
        screen.pass_time(500)
        self.talk("その次の質問")  # 続けて変わったら、最後に落ち着いて見られた第1版への選択とする
        self.assertIn(3, [f["version"] for f in screen.state["files"]])
        screen.pass_time(999)
        self.press()
        self.assert_refused(CHANGED)
        self.assertEqual(self.versions_sent, [1])
        screen.expect_refusals(1)
        screen.pass_time(1)
        self.press()
        self.assertEqual(self.versions_sent, [1, 3])
        self.assertEqual(self.holds(), [])

    def test_rows_moved_just_before_pressing(self) -> None:
        """保存12：新しい成果物ができて行がずれた直後に押したら、何も変えずに確認を求める。まだ見ていないものの保護を外さない"""
        screen = self.screen
        self.server.post("ai/start", service="image", confirm_stop="chat")
        screen.caught_up(self.server.post("demo/advance", seconds=12)["state"])
        aimed = screen.locate('[data-act="toggle-needed"]')  # いまは会話履歴の行にある
        self.picture()
        self.assertIn("画像", screen.text(".files tbody tr"))
        screen.pass_time(999)
        screen.page.click_at(*aimed)
        screen.see("一覧の行がずれた直後だったため、変更しませんでした。", ".toasts")
        self.assertEqual(screen.sent("files/evacuation"), [])
        self.assertEqual(screen.texts(".files .badge")[:2], ["未保存", "未保存"])
        screen.pass_time(1)
        self.press()
        [request] = screen.sent("files/evacuation")
        self.assertEqual(request["file"], self.file("output")["id"])
        self.assertEqual(screen.texts(".files .badge")[:2], ["保存不要", "未保存"])
        # 開き直した一覧は初めて見るものなので、開いてすぐに押しても、いま出ているものへの選択として受け付ける
        self.picture()
        screen.go("ホーム")
        screen.go("ファイル")
        self.press()
        self.assertEqual(screen.texts(".files .badge")[:3], ["保存不要", "保存不要", "未保存"])

    def test_restoring_on_an_old_list(self) -> None:
        """保存12：古い一覧で「未保存に戻す」を押した場合は、断らずに未保存のまま守る"""
        screen = self.screen
        self.press()
        self.assertEqual(screen.texts(".files .badge")[:1], ["保存不要"])
        screen.pass_time(1000)
        screen.freeze()
        self.talk_elsewhere("次の質問")
        self.assertEqual(self.holds(), ["unsaved"])
        screen.button("未保存に戻す")
        screen.settle()
        self.wait_for_update()
        self.assertEqual(screen.texts(".files .badge")[:1], ["未保存"])
        self.assertEqual(self.holds(), ["unsaved"])
        self.assertEqual(self.versions_sent, [1, None])

    def test_choice_after_a_reset(self) -> None:
        """保存13：初期化の前に見ていた一覧で「保存不要にする」を押すと断り、同じ番号と版の、別のデモの履歴を守る"""
        screen = self.screen
        requests = []
        # 画面が初期化に気付いた直後に押した場合も、気付く前の選択とみなす
        for noticed in (False, True):
            with self.subTest(noticed=noticed):
                requests.append(evacuation_request(screen.state, self.history, needed=False))
                if not noticed:
                    screen.freeze()
                state = self.another_demo()
                if noticed:
                    screen.caught_up(state)
                    screen.pass_time(999)
                self.press()
                self.assert_refused(RESET)
                self.assertEqual(screen.sent("files/evacuation"), requests)
                self.assertNotEqual(requests[-1]["instance"], state["instance"])
                screen.expect_refusals(1)
                if not noticed:
                    screen.thaw()
                screen.pass_time(1000)
        self.press()
        self.assertEqual(self.holds(), [])


class OldStopDialog(OldScreen):
    """第1版を出したままの停止の確認画面。"""

    CHECK, STOP = 'dialog input[type="checkbox"]', '[data-act="confirm-stop"]'

    def setUp(self) -> None:
        super().setUp()
        self.screen.act("stop-pod")
        self.show_size("dialog .unsaved-list .file-size")

    def check(self, **options: Any) -> None:
        self.screen.click(self.CHECK, **options)

    def assert_not_checked(self) -> None:
        """チェックが外れていて、停止のボタンを押せない。"""
        page = self.screen.page
        self.assertFalse(page.evaluate(f"document.querySelector('{self.CHECK}').checked"))
        self.assertTrue(page.evaluate(f"document.querySelector('{self.STOP}').disabled"))

    def stop(self) -> str:
        """停止のボタンを押し、停止し終えるだけの時間がたった後の、Podの状態を返す。

        受け付けた直後は、先にAIを終了するため、まだ「稼働中」と出る。すぐに見ても、断られたかは分からない。
        """
        self.screen.click(self.STOP)
        self.screen.settle()
        return self.server.post("demo/advance", seconds=30)["state"]["pod"]["state"]

    def test_confirmed_before_an_update(self) -> None:
        """保存08：古い一覧を確認して停止を押すと断り、確認画面を開いたまま、新しい一覧の確認を求める"""
        screen = self.screen
        seen = stop_request(screen.state)
        self.check()
        screen.freeze()
        self.talk_elsewhere("次の質問")
        self.assertEqual(self.stop(), "running")
        self.wait_for_update()
        self.assertIn("いまの一覧を、もう一度確認してください。", screen.text("dialog"))
        self.assert_not_checked()
        self.assertEqual(screen.sent("pod/stop"), [seen])
        self.assertEqual(self.holds(), ["unsaved"])
        screen.expect_refusals(1)

    def test_list_changes_while_checking(self) -> None:
        """保存12：チェックを押している間に一覧が変わったら、見ていた一覧への確認とみなして外す。確認し直せば停止できる"""
        screen = self.screen
        self.watch_activity()
        screen.stop_clock()
        screen.freeze()
        self.talk_elsewhere("次の質問")
        self.assertEqual(screen.text(self.size), self.old)
        self.check(held=self.wait_for_update)
        screen.see("確認した後に、未保存の成果物が変わりました。", "dialog")
        self.assert_not_checked()
        # 変わってすぐに入れ直したチェックも、同じように扱う
        self.check()
        self.assert_not_checked()

        screen.pass_time(1000)
        self.check()
        self.assertEqual(self.stop(), "stopped")
        [request] = screen.sent("pod/stop")
        self.assertEqual(request["acknowledged"], [{"id": self.history, "version": 2}])

    def test_reopened_dialog(self) -> None:
        """保存12：確認画面を開き直したときは、開いてすぐのチェックも、いま出ている一覧への確認として受け付ける"""
        screen = self.screen
        screen.stop_clock()
        screen.button("戻る")
        screen.gone("dialog")
        self.talk("次の質問")
        screen.act("stop-pod")
        self.check()
        self.assertFalse(screen.exists("dialog .dialog-warning"))
        self.assertEqual(self.stop(), "stopped")
        [request] = screen.sent("pod/stop")
        self.assertEqual(request["acknowledged"], [{"id": self.history, "version": 2}])

    def test_confirmed_before_a_reset(self) -> None:
        """保存13：初期化に気付く前の確認画面で停止を押すと断り、確認画面を閉じて理由を残す。確認し直せば停止できる"""
        screen = self.screen
        seen = stop_request(screen.state)
        self.check()
        screen.freeze()
        new = stop_request(self.another_demo())
        # 一覧の番号と版は同じなので、それだけでは見分けられない
        self.assertEqual(new["acknowledged"], seen["acknowledged"])
        self.assertEqual(self.stop(), "running")
        self.assertFalse(screen.exists("dialog"))
        self.assertIn(RESET, screen.text(".toasts"))
        self.assertEqual(screen.state["unsaved"], [self.history])
        self.assertEqual(screen.sent("pod/stop"), [seen])
        screen.expect_refusals(1)

        screen.act("stop-pod")
        self.assert_not_checked()
        self.check()
        self.assertEqual(self.stop(), "stopped")
        self.assertEqual(screen.sent("pod/stop"), [seen, new])

    def test_nothing_unsaved_before_a_reset(self) -> None:
        """保存13：未保存が1件もない確認画面から停止を押した場合も、初期化の後なら断る"""
        screen = self.screen
        give_up = evacuation_request(screen.state, self.history, needed=False)
        screen.caught_up(self.server.post("files/evacuation", **give_up)["state"])
        screen.see("未保存の成果物 ありません。", "dialog")
        screen.freeze()
        self.server.post("demo/reset")
        self.assertEqual(self.stop(), "running")
        self.assertFalse(screen.exists("dialog"))
        self.assertIn(RESET, screen.text(".toasts"))
        [request] = screen.sent("pod/stop")
        self.assertEqual(request["acknowledged"], [])
        screen.expect_refusals(1)

    def test_dialog_closes_when_the_reset_is_noticed(self) -> None:
        """保存13：確認している間の初期化に画面が気付いたら、これまでどおり確認画面を閉じる。前のチェックは残さない"""
        screen = self.screen
        self.check()
        screen.caught_up(self.another_demo())
        screen.gone("dialog")
        self.assertEqual(screen.sent("pod/stop"), [])
        screen.act("stop-pod")
        self.assert_not_checked()


class ResetWhileChoosing(PlaceTest, OldScreen):
    """保存先を選んでいる間に、デモが初期化された場合。"""

    def setUp(self) -> None:
        super().setUp()
        self.screen.open("ai/chat")

    def choose_over_a_reset(self, button: str, *, noticed: bool) -> dict[str, Any]:
        """保存先を選び終える前に、別のデモに変わる。`noticed` は、画面がそれに気付いているか。"""
        screen = self.screen
        screen.page.evaluate(HOLD_PICKER)
        screen.button(button)
        screen.page.wait("asked === 1")
        if not noticed:
            screen.freeze()
        state = self.another_demo()
        if noticed:
            screen.caught_up(state)
        return state

    def finish_choosing(self) -> None:
        self.screen.page.evaluate("choose()")
        self.screen.settle()
        self.assertIn(RESET, self.screen.text(".toasts"))
        self.assertEqual(self.screen.saved_files, {})
        self.assertEqual(self.screen.sent("files/saved"), self.saved)
        self.screen.expect_refusals(1)

    saved: list[dict[str, Any]] = []

    def test_other_history_is_not_written(self) -> None:
        """保存13：選んだ場所に、初期化の後にできた別のデモの履歴を書かない。「手元に保存済み」にもしない"""
        for noticed in (True, False):
            with self.subTest(noticed=noticed):
                self.choose_over_a_reset("手元に保存", noticed=noticed)
                self.finish_choosing()
                self.assertEqual(self.file("conversation")["evacuation"], "unsaved")
                self.assertEqual(self.holds(), ["unsaved"])
                self.screen.reload()

    def test_old_copy_is_gone(self) -> None:
        """保存13：保存済みの場所を選び直していたら、前の控えが残っていないことを知らせる。別のデモの「保存済み」は変えない"""
        screen = self.screen
        for noticed in (True, False):
            with self.subTest(noticed=noticed):
                screen.act("save-file")
                screen.see("手元に保存済み", ".chat-history")
                self.saved = screen.sent("files/saved")
                self.choose_over_a_reset("もう一度保存", noticed=noticed)
                self.deliver(self.history, "files/saved")
                self.finish_choosing()
                toasts = screen.text(".toasts")
                self.assertIn("前に保存したファイルは残っていません。", toasts)
                self.assertNotIn("「未保存」に戻す", toasts)
                time.sleep(0.7)  # 戻す処理が動いていれば、0.5秒ごとに送る
                self.assertEqual(self.file("conversation")["evacuation"], "saved")
                self.assertEqual(screen.sent("files/evacuation"), [])
                screen.expect_refusals(0)
                # 次の回のために、いまのデモで未保存からやり直す
                self.talk_elsewhere("次の質問")
                screen.reload()
                screen.see("未保存", ".chat-history")


if __name__ == "__main__":
    unittest.main()
