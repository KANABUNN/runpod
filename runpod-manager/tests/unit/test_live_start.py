"""実モデル用の画面：起動、見張り、終了。模擬の推論サーバーを、本番と同じ手順で動かす。"""

import os
import threading
import time
import unittest
from dataclasses import replace
from unittest import mock

from runpod_manager.core.failures import STOP_POD_YOURSELF
from runpod_manager.core.manager import CommandError
from runpod_manager.demo.runtime import DemoRuntime
from runpod_manager.web.api import Api
from tests.live import live, other_server


class StartingAndEnding(unittest.TestCase):
    def test_loading_then_ready(self) -> None:
        """第4回T03：503の間は「読込中」、確かめ終えてから「利用可能」にする"""
        with live(load_seconds=0.8) as screen:
            self.assertEqual(screen.chat["label"], "停止中")
            screen.run("ai/start", service="chat")
            labels: list[str] = []

            def watch() -> bool:
                label = screen.chat["label"]
                if label not in labels:
                    labels.append(label)
                return label == "利用可能"

            screen.until(watch)
            self.assertEqual(labels, ["読込中", "利用可能"])
            # 起動の途中は、どの段階かを示す
            [start] = [e for e in screen.logs if e["operation"] == "起動" and e["result"] == "success"]
            self.assertRegex(start["message"], r"モデルの読み込み \d+\.\d秒。VRAM 412 → 35,612 MiB")

    def test_arguments_and_environment(self) -> None:
        """第4回T03：依頼どおりの引数を配列で渡し、鍵は環境変数にも引数にも出さない"""
        secrets = {"HF_TOKEN": "hf_secret", "LLAMA_ARG_CTX_SIZE": "1", "RUNPOD_API_KEY": "rpa_secret"}
        with mock.patch.dict(os.environ, secrets), live() as screen:
            screen.start()
            [started] = screen.received("start")
            given = started["arguments"]
            paths = {"-m", "--mmproj", "--api-key-file", "--port"}
            fixed = [g for n, g in enumerate(given) if n == 0 or given[n - 1] not in paths]
            self.assertEqual(
                fixed,
                [
                    "-m", "--mmproj", "-ngl", "all", "-c", "8192", "-np", "1", "--host", "127.0.0.1",
                    "--port", "--alias", "gemma4-local", "--no-webui", "--reasoning", "off",
                    "--api-key-file", "--offline", "--cache-ram", "0", "--load-mode", "none",
                ],
            )  # fmt: skip
            self.assertEqual(set(started["environment"]) & set(secrets), set())
            # 鍵のファイルは、推論サーバーが読み終えた時点で消えている
            self.assertEqual(list(screen.place.glob("work/run-*")), [])
            key = screen.runtime.backend.server._client._key
            self.assertGreaterEqual(len(key), 40)
            self.assertNotIn(key, str(given))
            self.assertNotIn(key, str(screen.state) + str(screen.logs))
            # 管理画面が強制終了されたときに残った鍵も、次の起動で消える
            screen.end()
            left = screen.place / "work" / "run-0123456789abcdef"
            left.mkdir()
            (left / "key").write_text("前の起動の鍵", encoding="utf-8")
            screen.start()
            self.assertEqual(list(screen.place.glob("work/run-*")), [])

    def test_end_while_loading(self) -> None:
        """第4回T03：読み込みの途中でもやめられ、子プロセスもポートも残らない"""
        with live(load_seconds=30) as screen:
            screen.run("ai/start", service="chat")
            screen.until(lambda: screen.received("start"))
            self.assertIsNone(screen.chat["end_reason"])
            began = time.monotonic()
            screen.end()
            self.assertLess(time.monotonic() - began, 10)
            self.assertEqual(screen.chat["label"], "停止中")
            self.assertFalse(screen.runtime.backend.server.alive)
            self.assertIsNone(screen.failure)
            self.assertTrue(any("途中でやめました" in e["message"] for e in screen.logs))
            screen.behave()
            screen.start()

    def test_end(self) -> None:
        """第4回T11：終了すると、所有するプロセスが終わり、ポートとVRAMの解放を確かめる"""
        with live() as screen:
            screen.start()
            port = screen.runtime.backend.config.port
            screen.end()
            self.assertEqual(screen.chat["label"], "停止中")
            other_server(port).close()
            message = screen.logs[0]["message"]
            self.assertIn(f"ポート {port} の解放を確かめました", message)
            self.assertIn("起動前は 412 MiB", message)
            self.assertIn(STOP_POD_YOURSELF, message)

    def test_vram_not_released(self) -> None:
        """第4回T11：VRAMが起動前まで減らなければ、終わったことにせず警告する"""
        with live(waits={"vram_release": 1.0}) as screen:
            screen.start()
            screen.behave(vram_leak=9000)
            screen.run("ai/end", service="chat")
            screen.until(lambda: screen.failure)
            failure = screen.failure
            assert failure is not None
            self.assertEqual(failure["code"], "VRAM_RELEASE_TIMEOUT")
            self.assertIn("9,412 MiB", failure["cause"])
            screen.wait_longer(vram_release=60)
            screen.behave()
            screen.run("ai/recover", action="release")
            screen.until(lambda: screen.chat["state"] == "stopped")

    def test_died(self) -> None:
        """第4回T03：利用中に推論サーバーが終わったら、「利用可能」のままにしない"""
        with live() as screen:
            screen.start()
            screen.runtime.backend.server._child.kill()
            screen.until(lambda: screen.failure)
            failure = screen.failure
            assert failure is not None
            self.assertEqual(failure["code"], "AI_DIED")
            self.assertEqual(screen.chat["label"], "エラー")
            screen.run("ai/recover", action="retry")
            screen.until(lambda: screen.chat["state"] == "ready")

    def test_silent(self) -> None:
        """第4回T03：プロセスは動いていても応答がなくなれば、エラーにする"""
        with live(waits={"answer": 0.3, "lost": 1.0}) as screen:
            screen.start()
            screen.behave(silent_after_ready=True)
            screen.until(lambda: screen.failure)
            failure = screen.failure
            assert failure is not None
            self.assertEqual(failure["code"], "AI_SILENT")

    def test_closing_leaves_nothing(self) -> None:
        """第4回T11：管理画面を終えると、起動した推論サーバーも終わる"""
        with live() as screen:
            screen.start()
            port = screen.runtime.backend.config.port
            screen.close()
            self.assertFalse(screen.runtime.backend.server.alive)
            other_server(port).close()

    def test_request_while_closing(self) -> None:
        """第4回T11：管理画面を終えている途中に起動を頼まれても、片付けをやめず、起動もしない"""
        with live() as screen:
            screen.start()
            server, port = screen.runtime.backend.server, screen.runtime.backend.config.port
            # 見張りの応答を待っている間に、終了と、開いたままの画面からの起動が、続けて届いた
            busy = threading.Event()
            server._commands.put((lambda _abandon: busy.wait(20), threading.Event()))
            closing = threading.Thread(target=screen.close)
            closing.start()
            screen.until(lambda: server._commands.qsize() == 1)
            server.prepare()
            server.launch()
            busy.set()
            closing.join(20)
            self.assertFalse(server.alive, "推論サーバーが残っています")
            self.assertEqual(len(screen.received("start")), 1)
            other_server(port).close()


class OnlyTheChat(unittest.TestCase):
    def test_others_are_not_connected(self) -> None:
        """第4回T10：ほかのAIは「未接続」で、直接要求しても起動も実行もしない"""
        with live() as screen:
            for name in ("tts", "image", "music", "score"):
                with self.subTest(name):
                    self.assertEqual(screen.service(name)["label"], "未接続")
                    for refused in (
                        screen.refused("ai/start", service=name),
                        screen.refused("ai/end", service=name),
                        screen.refused(
                            "jobs/submit", **{**screen.question("あ"), "service": name}
                        ),
                    ):
                        self.assertIn("まだ接続していません", refused.message)
            self.assertEqual(screen.received(), [])

    def test_demo_and_pod_commands(self) -> None:
        """第4回T10：デモ、Podの停止、予約、自動停止、ファイルの操作は、直接要求しても行わない"""
        with live() as screen:
            extra = Api(DemoRuntime()).command_names - screen.api.command_names
            self.assertGreater(len(extra), 20)
            for name in sorted(extra):
                with self.subTest(name):
                    refused = screen.refused(name)
                    self.assertEqual((refused.code, refused.status), ("NOT_AVAILABLE", 409))
            self.assertIn("RunpodでPodを停止", screen.refused("pod/stop").message)
            # 管理ロジックを直接呼んでも、Podには触れない
            for call in (
                lambda m: m.stop_pod([]),
                lambda m: m.recheck_pod(),
                lambda m: m.extend_idle(),
                lambda m: m.update_settings({}),
            ):
                with self.assertRaises(CommandError):
                    call(screen.runtime.manager)

    def test_no_idle_stop(self) -> None:
        """第4回T10：操作のない時間が過ぎても、予告も停止もしない。料金は作らず、注意を示す"""
        with live() as screen:
            screen.start()
            manager = screen.runtime.manager
            manager.settings = replace(
                manager.settings, idle=replace(manager.settings.idle, enabled=True, idle_minutes=1)
            )
            later = manager.clock.session_now() + 24 * 3600
            manager.clock.session_now = lambda: later  # type: ignore[method-assign]
            for _ in range(3):
                state = screen.state
            self.assertIsNone(state["idle"])
            self.assertIsNone(state["billing"])
            self.assertIsNone(state["settings"])
            self.assertEqual(state["pod"]["state"], "running")
            self.assertIsNone(state["operation"])
            self.assertEqual(screen.chat["label"], "利用可能")
            self.assertEqual(screen.api.meta()["stop_notice"], STOP_POD_YOURSELF)


if __name__ == "__main__":
    unittest.main()
