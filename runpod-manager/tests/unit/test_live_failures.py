"""実モデル用の画面：起動できない理由ごとの、状態、案内、片付け。"""

import socket
import unittest
from typing import Any

from model_lock import RECORD
from tests.live import Live, live, other_server


class FailingStarts(unittest.TestCase):
    """起動できない理由ごとに、状態、案内、片付けを確かめる。"""

    def fails(self, screen: Live, code: str, *words: str) -> dict[str, Any]:
        screen.run("ai/start", service="chat")
        screen.until(lambda: screen.failure)
        failure = screen.failure
        assert failure is not None
        self.assertEqual(failure["code"], code, failure)
        self.assertEqual(screen.chat["label"], "エラー")
        said = failure["title"] + failure["cause"]
        for word in words:
            self.assertIn(word, said)
        self.assertTrue(failure["remedies"])
        # 失敗を、デモの返答で補わない
        refused = screen.refused("jobs/submit", **screen.question("こんにちは"))
        self.assertIn("起動すると実行できます", refused.message)
        self.assertEqual(screen.messages, [])
        return failure

    def recovers(self, screen: Live, **behavior: Any) -> None:
        """原因を直して再試行すると、利用できる。"""
        screen.behave(**behavior)
        screen.run("ai/recover", action="retry")
        screen.until(lambda: screen.chat["state"] == "ready")
        self.assertEqual(screen.ask("こんにちは")["status"], "done")

    def test_not_installed(self) -> None:
        """第4回T03：モデルを置いていなければ「未導入」と示し、起動も取得も始めない"""
        with live() as screen:
            folder = next((screen.stage / "models" / "gemma-rehearsal").iterdir())
            (folder / RECORD).rename(folder / "別の名前")
            screen.reopen()
            self.assertEqual(screen.chat["label"], "未導入")
            reason = screen.chat["start_reason"]
            # 取得している最中にも同じ表示になるので、止まったとは言わない
            self.assertIn("準備が、まだ終わっていません", reason)
            self.assertIn("取得している途中なら、終わるまで待ってください", reason)
            self.assertIn("この画面からは、取得しません", reason)
            self.assertEqual(screen.refused("ai/start", service="chat").message, reason)
            self.assertEqual(screen.received(), [])

    def test_ready_after_the_preparation(self) -> None:
        """第4回T03：画面を開いたまま準備を終えても、読み込み直さずに起動できるようになる"""
        with live() as screen:
            folder = next((screen.stage / "models" / "gemma-rehearsal").iterdir())
            (folder / RECORD).rename(folder / "別の名前")
            screen.reopen()
            self.assertEqual(screen.chat["label"], "未導入")
            (folder / "別の名前").rename(folder / RECORD)
            screen.runtime.backend.server._looked_at -= 60
            screen.until(lambda: screen.chat["label"] == "停止中")

    def test_wrong_size(self) -> None:
        """第4回T03：大きさが違うファイルは使わない"""
        with live() as screen:
            [body] = screen.stage.glob("models/gemma-rehearsal/*/rehearsal-model.gguf")
            body.write_bytes(body.read_bytes()[:-1])
            failure = self.fails(screen, "AI_FILES", "rehearsal-model.gguf", "大きさ")
            self.assertEqual(failure["stage"]["number"], 1)
            self.assertEqual(screen.received(), [])

    def test_broken_archive(self) -> None:
        """第4回T03：推論サーバーの配布物が1バイトでも違えば、展開も実行もしない"""
        with live() as screen:
            [archive] = screen.stage.glob("models/llama-rehearsal/*/rehearsal-server.tar.gz")
            data = bytearray(archive.read_bytes())
            data[len(data) // 2] ^= 1
            archive.write_bytes(data)
            self.fails(screen, "AI_FILES", "rehearsal-server.tar.gz", "ハッシュ値と一致しません")
            self.assertEqual(list(screen.place.glob("work/server/*/llama-server")), [])
            self.assertEqual(screen.received(), [])

    def test_port_in_use(self) -> None:
        """第4回T03：ほかのサーバーがポートを使っていれば、止めずに案内する"""
        with live() as screen:
            other = other_server(screen.runtime.backend.config.port)
            try:
                self.fails(screen, "AI_PORT", "ほかの処理", "止めていません")
                # 相手は、そのまま応じられる
                socket.create_connection(other.getsockname(), 5).close()
                other.accept()[0].close()
            finally:
                other.close()
            self.recovers(screen)

    def test_gpu(self) -> None:
        """第4回T03：GPUが見えない、または空きが足りなければ、起動しない"""
        with live(gpu_visible=False) as screen:
            self.fails(screen, "AI_GPU_UNREADABLE", "nvidia-smi")
            self.assertEqual(screen.received(), [])
            screen.behave(vram_before=20000)
            screen.run("ai/recover", action="retry")
            screen.until(lambda: screen.failure and screen.failure["code"] == "AI_GPU_SHORT")
            failure = screen.failure
            assert failure is not None
            self.assertIn("34,317 MiB 以上", failure["cause"])
            self.assertIn("空きは 26,068 MiB", failure["cause"])
            self.assertEqual(screen.received(), [])
            self.recovers(screen)

    def test_cpu_only(self) -> None:
        """第4回T03：GPUに載らずCPUだけで動いたら、応答があっても「利用可能」にしない"""
        with live(gpu=False) as screen:
            failure = self.fails(screen, "AI_GPU_NOT_USED", "CPUだけで動いている可能性")
            self.assertIn("no usable GPU found", failure["raw"])
            self.recovers(screen)

    def test_different_answers(self) -> None:
        """第4回T03：呼び名、版、画像入力、文脈枠、鍵の確かめ方が違えば、利用可能にしない"""
        for behavior, code, word in (
            ({"alias": "another-model"}, "AI_ALIAS", "another-model"),
            ({"build_info": "b9999-0123456789"}, "AI_SERVER_DIFFERENT", "b9999-0123456789"),
            ({"vision": False}, "AI_NO_VISION", "画像入力部"),
            ({"n_ctx": 4096}, "AI_CONTEXT", "4,096"),
            ({"key": "ignore"}, "AI_NOT_OURS", "一時鍵を確かめない"),
            ({"key": "refuse"}, "AI_KEY_REFUSED", "確かめられません"),
        ):
            with self.subTest(behavior), live(**behavior) as screen:
                self.fails(screen, code, word)
                screen.run("ai/recover", action="release")
                screen.until(lambda s=screen: s.chat["state"] == "stopped")
                self.assertIsNone(screen.failure)
                self.assertFalse(screen.runtime.backend.server.alive)

    def test_exit_while_loading(self) -> None:
        """第4回T03：読み込みの途中で終わったら、終了コードと、記録から分かる理由を伝える"""
        line = "./llama-server: error while loading shared libraries: libcuda.so.1: cannot open shared object file"
        with live(exit_code=127, exit_line=line) as screen:
            failure = self.fails(screen, "AI_EXITED", "終了コードは 127", "libcuda.so.1")
            self.assertIn("libcuda.so.1", failure["raw"])
            self.recovers(screen)

    def test_never_loaded(self) -> None:
        """第4回T03：上限の時間までに読み込みが終わらなければ、失敗として伝える"""
        with live(load_seconds=60, waits={"launch": 1.0}) as screen:
            self.fails(screen, "AI_START_TIMEOUT", "1秒待っても応答がありません")
            screen.wait_longer(launch=60)
            self.recovers(screen)


if __name__ == "__main__":
    unittest.main()
