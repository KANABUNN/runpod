"""今回の推定稼働料金（合格条件 T05 を含む）。"""

import unittest
from decimal import Decimal

from runpod_manager.core.billing import accrued_cost, format_usd
from tests.support import MINUTE, Demo


class Formula(unittest.TestCase):
    def test_cost_is_seconds_times_rate_over_3600(self) -> None:
        """稼働秒数 × 単価 ÷ 3,600"""
        rate = Decimal("0.60")
        self.assertEqual(accrued_cost(1800, rate), Decimal("0.30"))
        self.assertEqual(accrued_cost(2400, rate), Decimal("0.40"))
        self.assertEqual(accrued_cost(0, rate), 0)

    def test_rounding_happens_only_when_displayed(self) -> None:
        """計算は丸めず、表示のときに小数第2位へ四捨五入する"""
        self.assertAlmostEqual(float(accrued_cost(1, Decimal("0.60"))), 0.60 / 3600, places=15)
        self.assertEqual(format_usd(Decimal("0.005")), "0.01")
        self.assertEqual(format_usd(Decimal("0.0049999")), "0.00")
        self.assertEqual(format_usd(Decimal("12.345")), "12.35")

    def test_small_steps_do_not_accumulate_errors(self) -> None:
        """1秒ずつ1時間進めても、誤差がたまらない"""
        demo = Demo()
        for _ in range(3600):
            demo.wait(1)
        self.assertEqual(demo.cost, "0.60")
        self.assertAlmostEqual(demo.state["billing"]["seconds"], 3600, places=6)


class T05Billing(unittest.TestCase):
    def test_acceptance(self) -> None:
        """T05：30分で0.30、AI終了後さらに10分で0.40、Pod停止後の10分でも0.40のまま"""
        demo = Demo()
        demo.run("demo/scenario", scenario="T05")
        self.assertEqual(demo.state["billing"]["seconds"], 0)

        demo.run("demo/advance", seconds=30 * MINUTE)
        self.assertEqual(demo.cost, "0.30")

        demo.run("ai/end", service="chat")
        demo.runtime.advance_operations(10)
        self.assertIsNone(demo.state["current"])
        self.assertEqual(demo.cost, "0.30")

        demo.run("demo/advance", seconds=10 * MINUTE)
        self.assertEqual(demo.cost, "0.40")
        self.assertIs(demo.state["billing"]["active"], True)

        demo.run("pod/stop", instance=demo.instance, acknowledged=[])
        demo.runtime.advance_operations(10)
        self.assertEqual(demo.state["pod"]["state"], "stopped")
        demo.run("demo/advance", seconds=10 * MINUTE)
        self.assertEqual(demo.cost, "0.40")
        self.assertIs(demo.state["billing"]["active"], False)

    def test_counts_from_pod_start_not_ai_start(self) -> None:
        """AIを起動していない時間も加算し、AIの起動や切替で0に戻さない"""
        demo = Demo()
        demo.wait(20 * MINUTE)
        self.assertEqual(demo.cost, "0.20")
        demo.start("chat")
        demo.run("ai/start", service="image", confirm_stop="chat")
        demo.wait(10 * MINUTE)
        self.assertEqual(demo.cost, "0.30")

    def test_charge_continues_until_the_stop_is_confirmed(self) -> None:
        """停止を要求しただけでは加算を止めない"""
        demo = Demo()
        demo.run("pod/stop", instance=demo.instance, acknowledged=[])
        self.assertEqual(demo.state["pod"]["state"], "stopping")
        self.assertIs(demo.state["billing"]["active"], True)

    def test_unknown_state_is_estimated_as_running(self) -> None:
        """監視が切れている間は「不明」とし、稼働が続くものとして推定する"""
        demo = Demo()
        demo.wait(30 * MINUTE)
        demo.run("demo/disconnect")
        demo.wait(10 * MINUTE)
        self.assertIsNone(demo.state["billing"]["active"])
        self.assertEqual(demo.cost, "0.40")
        demo.run("monitor/reconnect")
        self.assertIs(demo.state["billing"]["active"], True)
        self.assertEqual(demo.cost, "0.40")


class Rate(unittest.TestCase):
    def settings(self, demo: Demo, rate: object) -> dict[str, object]:
        return {
            "rate": rate,
            "idle_enabled": False,
            "idle_minutes": 15,
            "notice_minutes": 2,
            "extend_minutes": 30,
        }

    def test_new_rate_applies_to_the_whole_session(self) -> None:
        """単価を変えると、今回の稼働全体を計算し直す"""
        demo = Demo()
        demo.wait(60 * MINUTE)
        demo.run("settings", **self.settings(demo, "0.79"))
        self.assertEqual(demo.cost, "0.79")

    def test_invalid_rates_are_refused(self) -> None:
        """数字でない単価、範囲外、細かすぎる単価は受け付けない"""
        demo = Demo()
        for rate in ("", "abc", "NaN", "Infinity", "-1", "0", "1000", "0.12345", None, True):
            with self.subTest(rate=rate):
                self.assertEqual(
                    demo.refused("settings", **self.settings(demo, rate)).code, "INVALID_INPUT"
                )
        self.assertEqual(demo.state["settings"]["rate"], "0.60")

    def test_refusal_uses_the_name_on_the_screen(self) -> None:
        """範囲外の時間を断る文は、画面に出ている項目名で伝える"""
        demo = Demo()
        for field, name in (
            ("idle_minutes", "予告までの時間"),
            ("notice_minutes", "予告から停止まで"),
            ("extend_minutes", "延長1回の時間"),
        ):
            with self.subTest(field=field):
                values = {**self.settings(demo, "0.60"), field: 0}
                self.assertTrue(demo.refused("settings", **values).message.startswith(name))


if __name__ == "__main__":
    unittest.main()
