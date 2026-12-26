"""AIの起動・切替・終了と、障害からの復旧（合格条件 T02・T03・T04 を含む）。"""

import unittest
from dataclasses import replace
from typing import Any

from runpod_manager.backend.base import MonitorUnavailable
from runpod_manager.core.failures import start_crashed
from tests.support import JOBS, START, Demo, stop_request

SERVICES = ("chat", "tts", "image", "music", "score")


class T02StartAndSwitch(unittest.TestCase):
    def test_repeated_clicks_start_only_once(self) -> None:
        """T02：起動を連打しても、起動は1回だけ"""
        demo = Demo()
        results = []
        for _ in range(6):
            results.append(demo.run("ai/start", service="chat")["status"])
            demo.wait(0.05)
        self.assertEqual(results, ["accepted"] + ["already"] * 5)
        demo.wait(10)
        self.assertEqual(demo.run("ai/start", service="chat")["status"], "already")
        self.assertEqual(demo.starts("chat"), 1)
        self.assertEqual(demo.running, ["chat"])
        started = [e for e in demo.logs if e["operation"] == "起動" and e["result"] == "started"]
        self.assertEqual(len(started), 1)

    def test_other_ai_is_refused_while_starting(self) -> None:
        """T02：起動の途中で別のAIを選んでも、重ねて起動しない"""
        demo = Demo()
        demo.run("ai/start", service="chat")
        demo.refused("ai/start", service="image")
        demo.refused("ai/start", service="image", confirm_stop="chat")
        demo.wait(10)
        self.assertEqual(demo.running, ["chat"])

    def test_switch_needs_confirmation(self) -> None:
        """T02：確認なしの切替要求は断り、会話AIをそのまま維持する"""
        demo = Demo()
        demo.start("chat")
        self.assertEqual(demo.refused("ai/start", service="image").code, "CONFIRM_REQUIRED")
        # 確認画面を開いた後に、動いているAIが変わっていた場合
        self.assertEqual(
            demo.refused("ai/start", service="image", confirm_stop="tts").code, "CONFIRM_REQUIRED"
        )
        demo.wait(30)
        self.assertEqual(demo.states["chat"], "ready")
        self.assertEqual(demo.starts("image"), 0)

    def test_switch_releases_vram_before_starting(self) -> None:
        """T02：旧AIの終了 → VRAMの解放確認 → 新AIの起動 の順を守り、同時に動かさない"""
        demo = Demo()
        demo.start("chat")
        backend = demo.runtime.backend
        start_service = backend.start_service
        at_launch = []

        def recording_start(service: str) -> None:
            used = backend.observe().gpu.vram_used_mib
            at_launch.append((service, used <= backend.timings.vram_released_mib, demo.running))
            start_service(service)

        backend.start_service = recording_start
        demo.run("ai/start", service="image", confirm_stop="chat")
        for _ in range(200):
            self.assertLessEqual(len(demo.running), 1)
            demo.wait(0.05)
        # 起動を要求した時点で、VRAMは空き、ほかのAIは動いていない
        self.assertEqual(at_launch, [("image", True, [])])
        self.assertEqual(
            demo.states,
            {"chat": "stopped", "tts": "stopped", "image": "ready", "music": "stopped", "score": "stopped"},
        )

    def test_display_never_shows_two_usable_ais(self) -> None:
        """どの2つの切替でも、利用可能と表示するAIは常に1つまで"""
        for source in SERVICES:
            for target in SERVICES:
                if source == target:
                    continue
                with self.subTest(source=source, target=target):
                    demo = Demo()
                    demo.start(source)
                    demo.run("ai/start", service=target, confirm_stop=source)
                    for _ in range(40):
                        usable = [s for s, v in demo.states.items() if v in ("ready", "busy")]
                        self.assertLessEqual(len(usable), 1)
                        demo.wait(0.25)
                    self.assertEqual(demo.states[target], "ready")

    def test_ending_keeps_the_pod_running(self) -> None:
        """AIの終了ではPodを止めず、料金が続くことを記録に残す"""
        demo = Demo()
        demo.start("chat")
        demo.run("ai/end", service="chat")
        self.assertEqual(demo.states["chat"], "ending")
        self.assertEqual(demo.run("ai/end", service="chat")["status"], "already")
        demo.wait(10)
        self.assertEqual(demo.states["chat"], "stopped")
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertIn("利用料金は続きます", demo.logs[0]["message"])

    def test_uninstalled_ai_cannot_start(self) -> None:
        """未導入のAIは起動できない"""
        demo = Demo()
        demo.run("demo/installed", service="music", installed=False)
        self.assertEqual(demo.states["music"], "not_installed")
        self.assertIn("未導入", demo.refused("ai/start", service="music").message)


class T03Reservation(unittest.TestCase):
    def setUp(self) -> None:
        self.demo = Demo()
        self.demo.run("demo/scenario", scenario="T03")
        self.job = self.demo.submit("image")

    def job_status(self) -> str:
        return next(j["status"] for j in self.demo.state["jobs"] if j["id"] == self.job)

    def test_busy_ai_is_not_interrupted(self) -> None:
        """T03：処理中は、待つと選ばない限り切り替えも終了もしない"""
        demo = self.demo
        self.assertEqual(
            demo.refused("ai/start", service="tts", confirm_stop="image").code, "BUSY"
        )
        demo.refused("ai/end", service="image")
        demo.refused("jobs/cancel", job=self.job)
        self.assertEqual(self.job_status(), "running")

    def test_cancelled_reservation_never_switches(self) -> None:
        """T03：予約を取り消すと処理は続き、完了後も切り替わらない"""
        demo = self.demo
        result = demo.run("ai/start", service="tts", confirm_stop="image", wait=True)
        self.assertEqual(result["status"], "reserved")
        self.assertEqual(demo.state["reservation"], {"source": "image", "target": "tts"})
        demo.wait(60)
        self.assertEqual(self.job_status(), "running")

        demo.run("reservation/cancel")
        self.assertIsNone(demo.state["reservation"])
        self.assertEqual(self.job_status(), "running")

        demo.run("demo/hold", target="jobs", held=False)
        demo.wait(120)
        self.assertEqual(self.job_status(), "done")
        self.assertEqual(demo.states["image"], "ready")
        self.assertEqual(demo.starts("tts"), 0)

    def test_reservation_waits_for_the_whole_queue(self) -> None:
        """予約した切替は、待ち行列まで含めてすべて終わってから始まる"""
        demo = self.demo
        second = demo.submit("image")
        demo.run("ai/start", service="tts", confirm_stop="image", wait=True)
        demo.refused("jobs/submit", service="image", params=JOBS["image"], request_id="late")
        demo.run("demo/hold", target="jobs", held=False)
        while demo.starts("tts") == 0:
            statuses = {j["id"]: j["status"] for j in demo.state["jobs"]}
            demo.wait(0.5)
        self.assertEqual(statuses, {self.job: "done", second: "done"})
        demo.wait(20)
        self.assertEqual(demo.states["tts"], "ready")
        self.assertIsNone(demo.state["reservation"])

    def test_reservation_target_can_change(self) -> None:
        """予約先を選び直すと、最後に選んだAIだけに切り替わる"""
        demo = self.demo
        demo.run("ai/start", service="tts", confirm_stop="image", wait=True)
        self.assertEqual(
            demo.run("ai/start", service="tts", confirm_stop="image", wait=True)["status"],
            "already",
        )
        demo.run("ai/start", service="music", confirm_stop="image", wait=True)
        self.assertEqual(demo.state["reservation"]["target"], "music")
        demo.run("demo/hold", target="jobs", held=False)
        demo.wait(60)
        self.assertEqual(demo.running, ["music"])
        self.assertEqual(demo.starts("tts"), 0)

    def test_queued_job_can_be_cancelled(self) -> None:
        """待ち行列の処理だけを取り消せる"""
        demo = self.demo
        waiting = demo.submit("image")
        self.assertEqual(demo.state["queue"], {"running": 1, "waiting": 1})
        demo.run("jobs/cancel", job=waiting)
        self.assertEqual(demo.state["queue"], {"running": 1, "waiting": 0})
        self.assertEqual(self.job_status(), "running")


class T04Failures(unittest.TestCase):
    def failure(self, demo: Demo) -> dict:
        failures = demo.state["failures"]
        self.assertEqual(len(failures), 1, failures)
        self.assertTrue(failures[0]["cause"])
        self.assertTrue(failures[0]["effect"])
        self.assertTrue(failures[0]["remedies"])
        self.assertTrue(failures[0]["actions"])
        self.assertTrue(failures[0]["raw"])
        return failures[0]

    def assert_nothing_usable(self, demo: Demo) -> None:
        self.assertEqual([s for s, v in demo.states.items() if v in ("ready", "busy")], [])

    def test_vram_release_failure_stops_the_switch(self) -> None:
        """T04：VRAMの解放に失敗したら、次のAIを起動せずに止まる"""
        demo = Demo()
        demo.run("demo/prepare", preset="vram_error")
        failure = self.failure(demo)
        self.assertEqual(failure["code"], "VRAM_RELEASE_TIMEOUT")
        self.assertEqual(failure["stage"], {"label": "VRAMの解放を確認", "number": 3, "total": 5})
        self.assertEqual(demo.starts("image"), 0)
        self.assertEqual(demo.states["chat"], "error")
        self.assert_nothing_usable(demo)
        # 時間がたっても、勝手に先へ進まない
        demo.wait(600)
        self.assertEqual(demo.starts("image"), 0)

        demo.run("ai/recover", action="retry")
        demo.wait(20)
        self.assertEqual(demo.state["failures"], [])
        self.assertEqual(demo.running, ["image"])
        self.assertEqual(demo.states["image"], "ready")

    def test_vram_release_failure_can_be_cleaned_without_starting(self) -> None:
        """T04：起動はやめて、片付けだけを行える"""
        demo = Demo()
        demo.run("demo/prepare", preset="vram_error")
        demo.run("ai/recover", action="release")
        demo.wait(20)
        self.assertEqual(demo.state["failures"], [])
        self.assertEqual(demo.running, [])
        self.assertEqual(set(demo.states.values()), {"stopped"})
        self.assertLessEqual(demo.state["metrics"]["gpu"]["vram_used_mib"], 600)

    def test_unreadable_vram_is_not_treated_as_released(self) -> None:
        """T04：VRAMの使用量を取得できないときは、「空いた」とも「0」ともみなさない"""
        for running in ("chat", None):
            with self.subTest(running=running):
                demo = Demo()
                if running:
                    demo.start(running)
                backend = demo.runtime.backend
                observe = backend.observe
                backend.observe = lambda observe=observe: replace(observe(), gpu=None)
                demo.run("ai/start", service="image", confirm_stop=running)
                demo.wait(60)
                failure = self.failure(demo)
                self.assertEqual(failure["code"], "VRAM_RELEASE_TIMEOUT")
                self.assertIn("VRAMの使用量を取得できず", failure["cause"])
                self.assertNotIn("MiB", failure["cause"])
                self.assertEqual(demo.starts("image"), 0)
                self.assert_nothing_usable(demo)

                backend.observe = observe
                demo.run("ai/recover", action="retry")
                demo.wait(20)
                self.assertEqual(demo.running, ["image"])

    def test_start_crash_and_retry(self) -> None:
        """T04：起動の途中で落ちたら「利用可能」にせず、再試行で復帰できる"""
        demo = Demo()
        demo.run("demo/prepare", preset="start_error")
        failure = self.failure(demo)
        self.assertEqual(failure["code"], "AI_START_CRASHED")
        self.assertEqual(
            failure["stage"],
            {"label": "「会話・画像認識」のモデルを読み込み", "number": 2, "total": 3},
        )
        self.assertEqual(demo.states["chat"], "error")
        self.assert_nothing_usable(demo)
        demo.run("ai/recover", action="retry")
        demo.wait(20)
        self.assertEqual(demo.states["chat"], "ready")
        self.assertEqual(demo.running, ["chat"])

    def test_start_timeout_and_other_ai(self) -> None:
        """T04：応答がないまま時間切れになったら止まる。別のAIを選ぶと、片付けてから起動する"""
        demo = Demo()
        demo.run("demo/fault", fault="start_timeout", armed=True)
        demo.run("ai/start", service="music")
        for _ in range(60):
            self.assertNotEqual(demo.states["music"], "ready")
            demo.wait(0.5)
        failure = self.failure(demo)
        self.assertEqual(failure["code"], "AI_START_TIMEOUT")
        self.assertEqual(failure["stage"], {"label": "応答を確認", "number": 3, "total": 3})
        self.assertEqual(demo.states["music"], "error")

        demo.run("ai/start", service="tts")
        demo.wait(20)
        self.assertEqual(demo.running, ["tts"])
        self.assertEqual(demo.states["tts"], "ready")
        self.assertEqual(demo.state["failures"], [])

    def test_lost_monitor_is_unknown_not_stopped(self) -> None:
        """T04：監視が切れたら「不明」。停止済みやゼロにせず、操作も受け付けない"""
        demo = Demo()
        demo.start("chat")
        demo.run("demo/disconnect")
        state = demo.state
        self.assertEqual(self.failure(demo)["code"], "MONITOR_LOST")
        self.assertIs(state["known"], False)
        self.assertEqual(state["pod"]["state"], "unknown")
        self.assertIs(state["metrics"]["known"], False)
        self.assertIsNone(state["storage"]["temp_free_gb"])
        # 最後に確認できた値は、確認した時刻と一緒に残す
        self.assertGreater(state["metrics"]["gpu"]["vram_used_mib"], 30_000)
        self.assertEqual(state["metrics"]["taken_at"], state["pod"]["confirmed_at"])
        for name, payload in (
            ("ai/start", {"service": "image", "confirm_stop": "chat"}),
            ("ai/end", {"service": "chat"}),
            ("pod/stop", {"instance": demo.instance, "acknowledged": []}),
            ("jobs/submit", {"service": "chat", "params": JOBS["chat"], "request_id": "x"}),
        ):
            self.assertIn("再接続", demo.refused(name, **payload).message)

        demo.run("monitor/reconnect")
        self.assertEqual(demo.state["failures"], [])
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertEqual(demo.states["chat"], "ready")

    def test_lost_monitor_pauses_an_operation(self) -> None:
        """T04：起動の途中で監視が切れても、完了とも失敗とも決めつけず、再接続後に続ける"""
        demo = Demo()
        demo.run("ai/start", service="chat")
        demo.wait(1)
        demo.run("demo/disconnect")
        demo.wait(300)
        self.assertTrue(demo.state["operation"]["paused"])
        self.assertNotEqual(demo.states["chat"], "ready")
        self.assertEqual([f["code"] for f in demo.state["failures"]], ["MONITOR_LOST"])
        demo.run("monitor/reconnect")
        demo.wait(10)
        self.assertEqual(demo.states["chat"], "ready")
        self.assertEqual(demo.starts("chat"), 1)

    def test_lost_period_is_not_waiting_time(self) -> None:
        """T04：監視が切れていた時間は待ち時間に数えず、再接続した直後に時間切れとみなさない"""
        demo = Demo()
        demo.run("demo/fault", fault="start_timeout", armed=True)
        demo.run("ai/start", service="music")
        demo.wait(5)
        demo.run("demo/disconnect")
        demo.wait(600)
        demo.run("monitor/reconnect")
        self.assertEqual(demo.state["failures"], [])
        self.assertIsNotNone(demo.state["operation"])
        demo.wait(30)
        self.assertEqual(self.failure(demo)["code"], "AI_START_TIMEOUT")

    def cut(self, demo: Demo, request: str, *, arrives: bool) -> None:
        """次に `request` を呼んだ瞬間に接続を切る。`arrives` は、要求がPodに届いたかどうか。"""
        backend = demo.runtime.backend
        real = getattr(backend, request)

        def lost(*args: Any) -> None:
            delattr(backend, request)
            if arrives:
                real(*args)
            backend.connected = False
            raise MonitorUnavailable("connection reset by peer")

        setattr(backend, request, lost)

    def test_connection_lost_while_starting(self) -> None:
        """T04：起動を要求した瞬間に切れたら「不明」にし、再接続後に実際の状態から判断する"""
        for arrives in (True, False):
            with self.subTest(arrives=arrives):
                demo = Demo()
                self.cut(demo, "start_service", arrives=arrives)
                demo.run("ai/start", service="chat")
                self.assertEqual(self.failure(demo)["code"], "MONITOR_LOST")
                self.assertEqual(demo.state["pod"]["state"], "unknown")
                self.assertFalse(demo.state["known"])
                demo.wait(120)
                demo.run("monitor/reconnect")
                demo.wait(40)
                if not arrives:
                    failure = self.failure(demo)
                    self.assertEqual(failure["code"], "AI_START_TIMEOUT")
                    self.assertIn("処理が始まりません", failure["cause"])
                    self.assert_nothing_usable(demo)
                    self.assertEqual(demo.starts("chat"), 0)
                    demo.run("ai/recover", action="retry")
                    demo.wait(20)
                self.assertEqual(demo.states["chat"], "ready")
                self.assertEqual(demo.starts("chat"), 1)
                self.assertEqual(demo.state["failures"], [])

    def test_cause_says_only_what_the_record_shows(self) -> None:
        """起動の失敗の原因は、原文から分かることだけを書く"""
        for raw, expected in (
            ("torch.OutOfMemoryError: CUDA out of memory.", "メモリー不足を示す記録があります"),
            ("FileNotFoundError: model.gguf", "原文で確認してください"),
            ("", "記録は取得できませんでした"),
        ):
            with self.subTest(raw=raw):
                failure = start_crashed(START, "chat", raw)
                self.assertIn(expected, failure.cause)
                self.assertEqual(failure.raw, raw or None)

    def test_connection_lost_while_submitting(self) -> None:
        """処理を頼んだ瞬間に切れたら、できたとも、できなかったとも言わない"""
        demo = Demo()
        demo.start("chat")
        self.cut(demo, "submit_job", arrives=True)
        error = demo.refused(
            "jobs/submit", service="chat", params=JOBS["chat"], request_id="request-lost"
        )
        self.assertEqual(error.code, "MONITOR_LOST")
        self.assertIn("結果を確認できません", str(error))
        self.assertEqual(demo.state["pod"]["state"], "unknown")
        demo.run("monitor/reconnect")
        self.assertEqual(demo.state["queue"], {"running": 1, "waiting": 0})

    def test_failed_job_keeps_the_ai_usable(self) -> None:
        """処理の失敗では成果物を作らず、AIは使い続けられる"""
        demo = Demo()
        demo.start("tts")
        demo.run("demo/fault", fault="job", armed=True)
        demo.submit("tts")
        demo.wait(20)
        self.assertEqual(demo.state["jobs"][0]["status"], "failed")
        self.assertEqual(demo.files(kind="output"), [])
        self.assertEqual(demo.states["tts"], "ready")
        self.assertEqual(demo.logs[0]["code"], "JOB_FAILED")
        demo.submit("tts")
        demo.wait(20)
        self.assertEqual(len(demo.files(kind="output")), 1)


class PodStop(unittest.TestCase):
    def test_unsaved_files_must_be_acknowledged(self) -> None:
        """未保存の成果物は、いまの一覧を確認したときだけ停止へ進む"""
        demo = Demo()
        demo.start("image")
        demo.submit("image")
        demo.wait(20)
        nothing = {"instance": demo.instance, "acknowledged": []}
        self.assertEqual(demo.refused("pod/stop", **nothing).code, "UNSAVED_CHANGED")
        seen = stop_request(demo.state)
        self.assertEqual(len(seen["acknowledged"]), 1)
        # 確認した後に成果物が増えた場合
        demo.submit("image")
        demo.wait(20)
        self.assertEqual(demo.refused("pod/stop", **seen).code, "UNSAVED_CHANGED")
        self.assertEqual(demo.state["pod"]["state"], "running")
        demo.stop_pod()
        demo.wait(20)
        self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_running_jobs_and_transfers_block_the_stop(self) -> None:
        """処理中・待ち・転送中は停止できない"""
        demo = Demo()
        demo.run("demo/prepare", preset="unsaved")
        demo.run("demo/hold", target="transfers", held=True)
        demo.export(*demo.state["unsaved"])
        demo.wait(60)
        self.assertIn("転送中", demo.refused("pod/stop", **stop_request(demo.state)).message)
        demo.run("demo/prepare", preset="image_busy")
        demo.submit("image")
        message = demo.refused("pod/stop", **stop_request(demo.state)).message
        self.assertIn("処理中の作業が1件", message)
        self.assertIn("待ち行列に1件", message)

    def test_stop_clears_temporary_files_only(self) -> None:
        """停止すると一時領域は消え、永続領域は残る"""
        demo = Demo()
        demo.run("demo/prepare", preset="unsaved")
        persistent = len(demo.files(area="persistent"))
        demo.stop_pod()
        demo.wait(20)
        self.assertEqual(demo.files(area="temp"), [])
        self.assertEqual(len(demo.files(area="persistent")), persistent)
        self.assertIsNone(demo.state["metrics"]["gpu"])
        self.assertEqual(set(demo.states.values()), {"stopped"})
        self.assertIn("Runpodコンソール", demo.refused("ai/start", service="chat").message)

    def test_unconfirmed_stop_is_unknown(self) -> None:
        """停止を確認できなければ「停止済み」にせず、推定料金も止めない"""
        demo = Demo()
        demo.run("demo/fault", fault="pod_stop", armed=True)
        demo.run("pod/stop", instance=demo.instance, acknowledged=[])
        demo.wait(30)
        self.assertEqual(demo.state["pod"]["state"], "unknown")
        self.assertIsNone(demo.state["billing"]["active"])
        before = demo.state["billing"]["seconds"]
        demo.wait(60)
        self.assertAlmostEqual(demo.state["billing"]["seconds"] - before, 60, places=3)

        demo.run("pod/recheck")
        self.assertEqual(demo.state["pod"]["state"], "running")
        demo.run("pod/stop", instance=demo.instance, acknowledged=[])
        demo.wait(10)
        self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_connection_lost_while_stopping_the_pod(self) -> None:
        """停止を要求した瞬間に切れても「停止済み」とせず、課金が続くものとして扱う"""
        for arrives in (True, False):
            with self.subTest(arrives=arrives):
                demo = Demo()
                T04Failures.cut(self, demo, "request_pod_stop", arrives=arrives)
                demo.run("pod/stop", instance=demo.instance, acknowledged=[])
                self.assertEqual(demo.state["pod"]["state"], "unknown")
                self.assertIsNone(demo.state["billing"]["active"])
                before = demo.state["billing"]["seconds"]
                demo.wait(60)
                self.assertEqual(demo.state["billing"]["seconds"], before + 60)
                demo.run("monitor/reconnect")
                demo.wait(20)
                if not arrives:
                    self.assertEqual(demo.state["failures"][0]["code"], "POD_STOP_UNCONFIRMED")
                    self.assertEqual(demo.state["pod"]["state"], "unknown")
                    demo.run("pod/recheck")
                    self.assertEqual(demo.state["pod"]["state"], "running")
                    demo.run("pod/stop", instance=demo.instance, acknowledged=[])
                    demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "stopped")
                self.assertEqual(demo.state["failures"], [])

    def test_there_is_no_way_to_start_or_delete_the_pod(self) -> None:
        """Podの起動・削除・再起動の操作は用意しない"""
        names = " ".join(Demo().api.command_names)
        for word in ("delete", "terminate", "remove", "pod/start", "pod/resume", "restart"):
            self.assertNotIn(word, names)


if __name__ == "__main__":
    unittest.main()
