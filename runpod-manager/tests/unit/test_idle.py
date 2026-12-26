"""アイドル停止（合格条件 T06 を含む）。"""

import unittest

from runpod_manager.core.idle import IdleEvent, IdleRules, IdleWatcher
from tests.support import MINUTE, Demo, evacuation_request


class T06IdleStop(unittest.TestCase):
    def phase(self, demo: Demo) -> str:
        return demo.state["idle"]["phase"]

    def assert_held(self, demo: Demo, code: str) -> None:
        """期限を大きく過ぎても、この理由で停止も予告もしない。"""
        demo.wait(120 * MINUTE)
        idle = demo.state["idle"]
        self.assertEqual(idle["phase"], "held")
        self.assertIs(idle["overdue"], True)
        self.assertIn(code, [hold["code"] for hold in idle["holds"]])
        self.assertNotEqual(demo.state["pod"]["state"], "stopped")

    def test_disabled_by_default(self) -> None:
        """初期値は無効で、何時間たっても停止しない"""
        demo = Demo()
        self.assertIs(demo.state["settings"]["idle_enabled"], False)
        demo.wait(24 * 60 * MINUTE)
        self.assertEqual(self.phase(demo), "disabled")
        self.assertEqual(demo.state["pod"]["state"], "running")

    def test_notice_then_stop(self) -> None:
        """T06：通常の待機では、15分で予告し、さらに2分で模擬停止する"""
        demo = Demo()
        demo.start("chat")
        demo.idle_rules()
        demo.wait(15 * MINUTE - 1)
        self.assertEqual(self.phase(demo), "counting")
        demo.wait(1)
        self.assertEqual(self.phase(demo), "notice")
        self.assertEqual(demo.state["idle"]["seconds_to_stop"], 2 * MINUTE)
        demo.wait(2 * MINUTE - 1)
        self.assertEqual(demo.state["pod"]["state"], "running")
        demo.wait(1)
        self.assertEqual(demo.state["operation"]["kind"], "pod_stop")
        demo.wait(20)
        self.assertEqual(demo.state["pod"]["state"], "stopped")
        cost = demo.cost
        demo.wait(60 * MINUTE)
        self.assertEqual(demo.cost, cost)

    def test_notice_can_be_cancelled(self) -> None:
        """T06：予告を取り消すと停止せず、0分から数え直す"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(15 * MINUTE)
        demo.run("idle/cancel")
        self.assertEqual(self.phase(demo), "counting")
        self.assertEqual(demo.state["idle"]["seconds_to_notice"], 15 * MINUTE)
        demo.wait(14 * MINUTE)
        self.assertEqual(self.phase(demo), "counting")
        demo.wait(1 * MINUTE)
        self.assertEqual(self.phase(demo), "notice")

    def test_notice_can_be_extended(self) -> None:
        """T06：延長すると、設定した30分の間は次の予告を出さない"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(15 * MINUTE)
        demo.run("idle/extend")
        self.assertIs(demo.state["idle"]["extended"], True)
        demo.wait(30 * MINUTE - 1)
        self.assertEqual(self.phase(demo), "counting")
        demo.wait(1)
        self.assertEqual(self.phase(demo), "notice")

    def test_activity_does_not_shorten_an_extension(self) -> None:
        """延長の後に操作しても、延長した時間は短くならない"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(15 * MINUTE)
        demo.run("idle/extend")
        demo.wait(1 * MINUTE)
        demo.run("activity")
        demo.wait(28 * MINUTE)
        self.assertEqual(self.phase(demo), "counting")

    def test_held_while_running_and_queued(self) -> None:
        """T06：処理中と待ち行列がある間は停止しない"""
        demo = Demo()
        demo.run("demo/scenario", scenario="T06")
        demo.submit("image")
        demo.submit("image")
        self.assert_held(demo, "running")
        self.assert_held(demo, "queued")

    def test_held_while_unsaved(self) -> None:
        """T06：未保存の成果物がある間は停止しない。保存すると数え直してから停止へ進む"""
        demo = Demo()
        demo.run("demo/scenario", scenario="T06")
        demo.run("demo/hold", target="jobs", held=False)
        demo.submit("image")
        demo.runtime.advance_operations(20)
        self.assert_held(demo, "unsaved")

        demo.save(*demo.state["unsaved"])
        self.assertEqual(self.phase(demo), "counting")
        self.assertGreater(demo.state["idle"]["seconds_to_notice"], 14 * MINUTE)
        demo.wait(17 * MINUTE + 30)
        self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_released_hold_counts_from_zero(self) -> None:
        """期限を過ぎてから保留の理由がなくなっても、すぐには止めず、0分から数え直す"""
        demo = Demo()
        demo.start("image")
        demo.idle_rules()
        demo.run("demo/hold", target="jobs", held=True)
        # 失敗した処理は成果物を残さないので、終わると保留の理由がなくなる
        demo.run("demo/fault", fault="job", armed=True)
        demo.submit("image")
        self.assert_held(demo, "running")
        demo.run("demo/hold", target="jobs", held=False)
        demo.runtime.advance_operations(60)
        self.assertEqual(demo.state["jobs"][0]["status"], "failed")
        self.assertEqual(self.phase(demo), "counting")
        self.assertEqual(demo.state["idle"]["seconds_to_notice"], 15 * MINUTE)

    def test_extension_ends_with_the_idle_stop(self) -> None:
        """延長中に無効へ変えたら、有効に戻しても延長は引き継がない"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(15 * MINUTE)
        demo.run("idle/extend")
        demo.idle_rules(enabled=False)
        demo.wait(1)
        demo.idle_rules()
        self.assertIs(demo.state["idle"]["extended"], False)
        self.assertEqual(demo.state["idle"]["seconds_to_notice"], 15 * MINUTE)

    def test_files_marked_unneeded_do_not_hold(self) -> None:
        """「保存不要」にした成果物は、保留の理由にしない"""
        demo = Demo()
        demo.run("demo/prepare", preset="unsaved")
        demo.idle_rules()
        [output] = demo.state["unsaved"]
        demo.run("files/evacuation", **evacuation_request(demo.state, output, needed=False))
        demo.wait(15 * MINUTE)
        self.assertEqual(self.phase(demo), "notice")

    def test_held_while_transferring(self) -> None:
        """T06：ファイルの転送中は停止しない"""
        demo = Demo()
        demo.run("demo/prepare", preset="unsaved")
        demo.idle_rules()
        demo.run("demo/hold", target="transfers", held=True)
        demo.export(*demo.state["unsaved"])
        self.assert_held(demo, "transfer")

    def test_held_while_unknown(self) -> None:
        """T06：状態不明の間は停止しない。再接続した直後にも止めない"""
        demo = Demo()
        demo.idle_rules()
        demo.run("demo/disconnect")
        self.assert_held(demo, "unknown")
        demo.run("monitor/reconnect")
        self.assertEqual(self.phase(demo), "counting")
        self.assertEqual(demo.state["idle"]["seconds_to_notice"], 15 * MINUTE)

    def test_hold_during_notice_withdraws_it(self) -> None:
        """予告の途中で状態不明になったら、予告を取り下げる"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(16 * MINUTE)
        self.assertEqual(self.phase(demo), "notice")
        demo.run("demo/disconnect")
        demo.wait(60 * MINUTE)
        self.assertEqual(self.phase(demo), "held")
        demo.run("monitor/reconnect")
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertTrue(any("予告を取り下げました" in e["message"] for e in demo.logs))

    def test_polling_is_not_activity(self) -> None:
        """画面の定期通信（状態とログの取得）は、操作に数えない"""
        demo = Demo()
        demo.idle_rules()
        for _ in range(15 * MINUTE):
            demo.api.state()
            demo.api.logs()
            demo.wait(1)
        self.assertEqual(self.phase(demo), "notice")

    def test_typing_is_activity_but_not_during_notice(self) -> None:
        """入力やクリックは操作に数える。予告中はボタンで選んでもらう"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(10 * MINUTE)
        demo.run("activity")
        self.assertEqual(demo.state["idle"]["seconds_to_notice"], 15 * MINUTE)
        demo.wait(15 * MINUTE)
        demo.run("activity")
        self.assertEqual(self.phase(demo), "notice")

    def test_button_during_notice_counts_as_use(self) -> None:
        """予告中でも、AIの起動などの操作をしたら使用中とみなす"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(16 * MINUTE)
        demo.run("ai/start", service="tts")
        demo.wait(20)
        self.assertEqual(demo.states["tts"], "ready")
        self.assertEqual(self.phase(demo), "counting")

    def test_long_jump_keeps_the_order(self) -> None:
        """24時間をまとめて進めても、17分の時点で停止し、料金もそこで止まる"""
        demo = Demo()
        demo.idle_rules()
        demo.wait(24 * 60 * MINUTE)
        self.assertEqual(demo.state["pod"]["state"], "stopped")
        self.assertAlmostEqual(demo.state["billing"]["seconds"], 17 * MINUTE + 3, delta=0.5)
        self.assertEqual(demo.cost, "0.17")

    def test_extend_and_cancel_need_a_notice(self) -> None:
        """予告が出ていないときの延長と取り消しは受け付けない"""
        demo = Demo()
        demo.idle_rules()
        self.assertEqual(demo.refused("idle/extend").code, "NO_NOTICE")
        self.assertEqual(demo.refused("idle/cancel").code, "NO_NOTICE")


class LateEvaluation(unittest.TestCase):
    def test_notice_time_is_kept_after_a_delay(self) -> None:
        """PCのスリープなどで判定が遅れても、予告から停止までの時間は必ず確保する"""
        rules = IdleRules(enabled=True, idle_minutes=15, notice_minutes=2)
        watcher = IdleWatcher()
        late = 180 * MINUTE
        self.assertIs(watcher.evaluate(late, rules, (), True), IdleEvent.NOTICE)
        self.assertEqual(watcher.status(late, rules, (), True).seconds_to_stop, 2 * MINUTE)
        self.assertIsNone(watcher.evaluate(late + 2 * MINUTE - 1, rules, (), True))
        self.assertIs(watcher.evaluate(late + 2 * MINUTE, rules, (), True), IdleEvent.STOP)


if __name__ == "__main__":
    unittest.main()
