"""更新や初期化の前に表示した画面から、操作が届いた場合の確認。

先に読み取っておいた状態（`seen`）から要求を組み立て、古い画面から届いたことにする。
その画面に出ていなかった内容の保護を、外したり、停止へ進めたりしないことを確かめる。
"""

import threading
import unittest
from typing import Any
from unittest import mock

from runpod_manager.core.manager import CommandError
from tests.support import Demo, evacuation_request, export_request, stop_request
from tests.unit.test_saving import IDLE_STOP, SavingTest


class AfterAnUpdate(SavingTest):
    """会話履歴の第1版を表示したままの画面で「保存不要」を選んだ場合。"""

    def setUp(self) -> None:
        super().setUp()
        self.demo.start("chat")
        self.demo.idle_rules()
        self.history = self.talk("第1版")
        self.seen = self.demo.state

    def test_choice_does_not_cover_the_update(self) -> None:
        """保存12：第1版を見て選んだ「保存不要」が追記の後に届いたら断り、17分30秒後も追記を読める（レビューの再現試験）"""
        demo = self.demo
        self.talk("第2版")
        request = evacuation_request(self.seen, self.history, needed=False)
        self.assertEqual(request["version"], 1)
        error = demo.refused("files/evacuation", **request)
        self.assertEqual((error.code, error.status), ("FILE_CHANGED", 409))
        self.assertEqual(
            error.message,
            "会話履歴が更新されました。内容を確認して、必要ならもう一度「保存不要にする」を選んでください。",
        )
        self.assertEqual(demo.state["unsaved"], [self.history])
        self.assertEqual(self.holds(), ["unsaved"])
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertIn("第2版".encode(), demo.api.file(self.history).data)
        # 断ったものを、変更したこととして記録しない
        self.assertNotIn("保存要否の変更", [entry["operation"] for entry in demo.logs])

    def test_only_the_current_version_is_accepted(self) -> None:
        """保存12：版を省いた要求、数ではない版、いまと違う版では「保存不要」にしない"""
        request = evacuation_request(self.seen, self.history, needed=False)
        without = {key: value for key, value in request.items() if key != "version"}
        wrong_type = [{**request, "version": value} for value in (None, True, "1", 1.0, [1])]
        for code, requests in (
            ("INVALID_INPUT", [without, *wrong_type]),
            ("FILE_CHANGED", [{**request, "version": value} for value in (0, 2, -1)]),
        ):
            for item in requests:
                with self.subTest(item=item):
                    self.assertEqual(self.demo.refused("files/evacuation", **item).code, code)
                    self.assertEqual(self.evacuation(self.history), "unsaved")

    def test_forgotten_version_is_refused_inside_too(self) -> None:
        """保存12：画面を通さない内部の呼び出しでも、版を渡し忘れたら「保存不要」にしない"""
        with self.assertRaises(CommandError) as caught:
            self.demo.runtime.manager.set_evacuation_needed(self.history, False)
        self.assertEqual(caught.exception.code, "FILE_CHANGED")
        self.assertEqual(self.evacuation(self.history), "unsaved")

    def test_latest_content_can_be_given_up_after_checking(self) -> None:
        """保存12：断られた後で、いまの版を確認して選び直せば「保存不要」になり、自動停止まで進む"""
        demo = self.demo
        self.talk("第2版")
        demo.refused("files/evacuation", **evacuation_request(self.seen, self.history, needed=False))
        self.mark(demo.state, self.history, needed=False)
        self.assertEqual((self.evacuation(self.history), self.holds()), ("not_needed", []))
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_protection_can_be_restored_from_an_old_screen(self) -> None:
        """保存12：「未保存に戻す」は守る向きの操作なので、版が変わっていても受け付ける"""
        demo = self.demo
        self.mark(self.seen, self.history, needed=False)
        old = demo.state
        self.talk("第2版")
        self.mark(demo.state, self.history, needed=False)
        self.assertEqual(self.holds(), [])
        self.mark(old, self.history, needed=True)
        self.assertEqual((self.evacuation(self.history), self.holds()), ("unsaved", ["unsaved"]))

    def test_nothing_slips_in_while_comparing(self) -> None:
        """保存12：版を照合してから変えるまでの間に、ほかの画面の操作は割り込めない"""
        demo = self.demo
        backend = demo.runtime.backend
        real = backend.set_evacuation_needed
        rival = threading.Thread(target=self.talk, args=("第2版",))

        def compare_and_set(*args: Any) -> bool:
            # ちょうど照合するときに、別の画面が会話を進めようとする
            rival.start()
            rival.join(0.3)
            self.assertTrue(rival.is_alive(), "順番を待たずに割り込みました")
            return real(*args)

        with mock.patch.object(backend, "set_evacuation_needed", compare_and_set):
            self.mark(self.seen, self.history, needed=False)
        rival.join(10)
        # 第2版は、選んだ後に増えた分なので守る
        self.assertIn("第2版".encode(), demo.api.file(self.history).data)
        self.assertEqual(self.evacuation(self.history), "unsaved")


class AfterAReset(SavingTest):
    """デモを初期化すると、ファイルの番号と版は1から振り直される。"""

    def chat(self, message: str) -> str:
        """会話AIを使えるようにして、会話履歴を1つ作る。"""
        if self.demo.states["chat"] != "ready":
            self.demo.start("chat")
        return self.talk(message)

    def requests(self, seen: dict[str, Any], history: str) -> list[tuple[str, dict[str, Any]]]:
        """その画面から送れる、停止と保存に関わる要求のすべて。"""
        return [
            ("pod/stop", stop_request(seen)),
            ("files/evacuation", evacuation_request(seen, history, needed=False)),
            ("files/evacuation", evacuation_request(seen, history, needed=True)),
            ("files/export", export_request(seen, history)),
        ]

    def test_consent_does_not_reach_another_history(self) -> None:
        """保存13：初期化前の停止の確認は、IDも版も同じ別の履歴があっても断る。確認し直せば停止できる（レビューの再現試験）"""
        demo = self.demo
        for command, payload in (
            ("demo/reset", {}),
            ("demo/prepare", {"preset": "chat_ready"}),
            ("demo/scenario", {"scenario": "T04"}),
        ):
            with self.subTest(command=command):
                self.chat("最初のデモ")
                old = stop_request(demo.state)
                demo.run(command, **payload)
                history = self.chat("別のデモ")
                new = stop_request(demo.state)
                # IDと版だけでは、前のデモのものと見分けられない
                self.assertEqual(old["acknowledged"], new["acknowledged"])

                error = demo.refused("pod/stop", **old)
                self.assertEqual((error.code, error.status), ("RESET", 409))
                self.assertIn("最初の状態に戻ったため、この操作は行いませんでした", error.message)
                demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "running")
                self.assertEqual(demo.state["unsaved"], [history])
                self.assertIn("別のデモ".encode(), demo.api.file(history).data)

                demo.run("pod/stop", **new)
                demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "stopped")
                demo.run("demo/reset")

    def test_empty_consent_is_refused_too(self) -> None:
        """保存13：未保存が1件もないときに出した停止の要求も、初期化の後に届いたら断る"""
        demo = self.demo
        old = stop_request(demo.state)
        self.assertEqual(old["acknowledged"], [])
        demo.run("demo/reset")
        self.assertEqual(demo.refused("pod/stop", **old).code, "RESET")
        demo.wait(20)
        self.assertEqual(demo.state["pod"]["state"], "running")

    def test_no_choice_reaches_another_history(self) -> None:
        """保存13：初期化前に選んだ「保存不要にする」「未保存に戻す」「手元に保存」も、同じ番号の別の履歴には効かない"""
        demo = self.demo
        history = self.chat("最初のデモ")
        old = self.requests(demo.state, history)
        demo.run("demo/reset")
        self.assertEqual(self.chat("別のデモ"), history)
        for evacuation in ("unsaved", "not_needed"):
            if evacuation == "not_needed":
                self.mark(demo.state, history, needed=False)
            for command, request in old:
                with self.subTest(evacuation=evacuation, command=command, request=request):
                    self.assertEqual(demo.refused(command, **request).code, "RESET")
                    self.assertEqual(self.evacuation(history), evacuation)
                    self.assertEqual(demo.state["transfers"], [])
                    self.assertEqual(demo.state["pod"]["state"], "running")

    def test_request_must_name_its_demo(self) -> None:
        """保存13：どのデモの画面から送ったのかが分からない要求は受け付けない。前の版で開いたままの画面には再読み込みを勧める"""
        demo = self.demo
        history = self.chat("最初の質問")
        for command, request in self.requests(demo.state, history):
            for value in (None, "", 1, "x" * 65):
                with self.subTest(command=command, instance=value):
                    error = demo.refused(command, **{**request, "instance": value})
                    self.assertEqual(error.code, "INVALID_INPUT")
        # 0.2.2の画面が送る形
        for command, old in (
            ("pod/stop", {"acknowledged": [{"id": history, "version": 1}]}),
            ("files/evacuation", {"file": history, "needed": False}),
            ("files/evacuation", {"file": history, "needed": True}),
            ("files/export", {"files": [history]}),
        ):
            with self.subTest(command=command, old=old):
                error = demo.refused(command, **old)
                self.assertEqual(error.code, "INVALID_INPUT")
                self.assertIn("再読み込み（F5）してから、もう一度操作してください", error.message)
        self.assertEqual(self.evacuation(history), "unsaved")
        self.assertEqual(demo.state["transfers"], [])
        self.assertEqual(demo.state["pod"]["state"], "running")

    def test_screen_from_before_a_restart(self) -> None:
        """保存13：サーバーを起動し直した後も、前の画面から届いた要求は断る"""
        history = self.chat("再起動の前")
        old = self.requests(self.demo.state, history)
        self.demo = Demo()
        self.assertEqual(self.chat("再起動の後"), history)
        for command, request in old:
            with self.subTest(command=command, request=request):
                self.assertEqual(self.demo.refused(command, **request).code, "RESET")
        self.assertEqual(self.demo.state["unsaved"], [history])


if __name__ == "__main__":
    unittest.main()
