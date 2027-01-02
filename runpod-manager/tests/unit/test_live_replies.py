"""実モデル用の画面：返答の受け取り、中断、途中の失敗。"""

import itertools
import json
import time
import unittest
from typing import Any

from runpod_manager.backend.gemma.sse import Reply, Unreadable
from tests.live import Live, live, spoken

SLOW = {"piece_seconds": 0.05}


def piece(content: str, finish: str | None = None) -> dict[str, Any]:
    """推論サーバーが送る、返答の1断片。"""
    return {"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]}


class Pieces(unittest.TestCase):
    """届いたバイト列の読み方だけを、いろいろな分かれ方で確かめる。"""

    def test_line_endings(self) -> None:
        """第4回T09：行末の種類が混ざっていても、どこで分かれて届いても、同じ返答になる"""
        rows = [piece("日本"), piece("語🍎"), piece("です。", "stop"), piece(""), "[DONE]"]
        for line, blank in itertools.product(("\n", "\r\n", "\r"), repeat=2):
            if (line, blank) == ("\r", "\n"):
                continue  # 合わせて1つの行末になる
            sent = b"".join(
                f"data: {row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)}{line}{blank}".encode()
                for row in rows
            )
            for size in (1, 2, 3, 7, len(sent)):
                with self.subTest(line=line, blank=blank, size=size):
                    reply = Reply()
                    for start in range(0, len(sent), size):
                        reply.feed(sent[start : start + size])
                    self.assertEqual(
                        (reply.text, reply.finish, reply.ended), ("日本語🍎です。", "stop", True)
                    )

    def test_text_after_the_end(self) -> None:
        """第4回T09：終わりを知らせた後に文章が続いたら、正しい返答とはみなさない"""
        reply = Reply()
        reply.feed(f"data: {json.dumps(piece('返答', 'stop'))}\n\n".encode())
        with self.assertRaises(Unreadable):
            reply.feed(f"data: {json.dumps(piece('続き'))}\n\n".encode())


class Replies(unittest.TestCase):
    """推論サーバーの返し方を変えて、正常と失敗を見分けるかを確かめる。"""

    def sent_next(self, screen: Live) -> None:
        """次の質問が普通に終わり、失敗した質問や返答の断片は、履歴に混ざらない。"""
        screen.behave()
        job = screen.ask("もう一度")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(spoken(screen.received("chat")[-1]), [("user", "もう一度")])

    def test_split_anywhere(self) -> None:
        """第4回T09：1バイトずつ届いても、文字化けも二重の表示もない"""
        text = "日本語と絵文字🍎、改行\nと「記号」が、途中で分かれて届く。"
        # 途中の様子を何度も見られるように、ゆっくり送らせる
        with live(text=text, split=1, piece_seconds=0.01) as screen:
            screen.start()
            job = screen.send("こんにちは")
            seen: list[str] = []

            def watch() -> bool:
                shown = [m["text"] for m in screen.messages if m["role"] == "assistant"]
                if shown and (not seen or seen[-1] != shown[0]):
                    seen.append(shown[0])
                return screen.job(job)["status"] == "done"

            screen.until(watch)
            self.assertEqual(seen[-1], text)
            # 少しずつ伸び、縮んだり入れ替わったりしない
            self.assertGreater(len(seen), 3)
            for before, after in zip(seen, seen[1:], strict=False):
                self.assertTrue(after.startswith(before), (before, after))
                self.assertNotIn("\ufffd", after)

    def test_normal_endings(self) -> None:
        """第4回T09：正常な完了と、長さの上限に達した完了を区別する。[DONE]がなくても欠けない"""
        with live() as screen:
            screen.start()
            for reply, note in (("normal", None), ("no_done", None), ("length", "上限"), ("reasoning", None)):
                with self.subTest(reply):
                    screen.behave(reply=reply, text="返答です")
                    job = screen.ask("質問")
                    self.assertEqual(job["status"], "done")
                    self.assertEqual(screen.reply(job["id"])["text"], "返答です")
                    if note is None:
                        self.assertIsNone(job["note"])
                    else:
                        self.assertIn(note, job["note"])
            # 内部の推論の内容は、どこにも残さない
            everything = str(screen.state) + str(screen.logs) + str(screen.received())
            self.assertNotIn("内部の", everything)

    def test_failures(self) -> None:
        """第4回T09：途中の切断や異常な応答は失敗として伝え、次の履歴に混ぜない"""
        with live() as screen:
            screen.start()
            for reply, code, word in (
                ("cut", "REPLY_CUT", "接続が切れました"),
                ("no_finish", "REPLY_UNFINISHED", "書き終えたという知らせがない"),
                ("error", "REPLY_ERROR", "失敗を知らせました"),
                ("garbage", "REPLY_UNREADABLE", "読み取れませんでした"),
                ("refuse", "REPLY_REFUSED", "受け付けませんでした"),
                ("empty", "REPLY_EMPTY", "空のまま"),
            ):
                with self.subTest(reply):
                    screen.behave(reply=reply)
                    job = screen.ask("秘密の質問です")
                    self.assertEqual((job["status"], job["code"]), ("failed", code))
                    cause, remedy = job["failure"]
                    self.assertIn(word, cause)
                    self.assertIn("入力欄に戻す", remedy)
                    # 推論サーバーの説明文に入っている入力の一部を、記録に残さない
                    self.assertNotIn("秘密の質問", str(screen.logs))
                    self.assertEqual(screen.chat["label"], "利用可能")
                    self.sent_next(screen)
                    screen.start_over()

    def test_silence(self) -> None:
        """第4回T09：始まらない、途中で止まる、合図だけが続く返答は、時間切れとして失敗にする"""
        with live(waits={"first": 0.6, "silence": 0.6}) as screen:
            screen.start()
            for reply in ("never", "silent", "ping"):
                with self.subTest(reply):
                    screen.behave(reply=reply)
                    job = screen.ask("質問")
                    self.assertEqual((job["status"], job["code"]), ("failed", "REPLY_SILENT"))
                    # 接続を切り、推論サーバーの側も止まっている
                    screen.until(lambda: screen.received("closed"))
                    self.sent_next(screen)
                    screen.start_over()

    def test_server_dies_while_writing(self) -> None:
        """第4回T09：返答の途中で推論サーバーが終わったら、返答もAIも失敗として伝える"""
        with live(reply="die", **SLOW) as screen:
            screen.start()
            job = screen.ask("質問")
            self.assertEqual((job["status"], job["code"]), ("failed", "SERVER_GONE"))
            failure = screen.failure
            assert failure is not None
            self.assertEqual(failure["code"], "AI_DIED")
            self.assertIn("足りなくなった", failure["cause"])
            # 途中までの文章は、失敗の印を付けて残す
            self.assertEqual(screen.reply(job["id"])["state"], "failed")
            screen.behave()
            screen.run("ai/recover", action="retry")
            screen.until(lambda: screen.chat["state"] == "ready")
            self.sent_next(screen)

    def test_interrupt(self) -> None:
        """第4回T09：生成中に中断でき、止まったことを確かめてから次を始める。断片は履歴に混ぜない"""
        with live(**SLOW) as screen:
            screen.start()
            job = screen.send("長い話をして")
            screen.until(lambda: len(screen.reply(job)["text"]) > 4 if len(screen.messages) > 1 else 0)
            self.assertEqual(screen.run("jobs/cancel", job=job)["message"], "中断しています。")
            done = screen.finished(job)
            self.assertEqual(done["status"], "interrupted")
            part = screen.reply(job)
            self.assertEqual(part["state"], "interrupted")
            self.assertGreater(len(part["text"]), 4)
            [closed] = screen.received("closed")
            self.assertGreater(closed["after"], 0)
            self.assertIn("止まったことを確かめました", screen.logs[0]["message"])
            self.sent_next(screen)

    def test_interrupt_before_the_first_word(self) -> None:
        """第4回T09：最初の文字が出る前でも中断でき、状態の取得は待たされない"""
        with live(reply="never") as screen:
            screen.start()
            job = screen.send("質問")
            screen.until(lambda: screen.received("chat"))
            began = time.monotonic()
            for _ in range(20):
                screen.state  # noqa: B018 生成中も、すぐに読み取れる
            self.assertLess(time.monotonic() - began, 1)
            screen.run("jobs/cancel", job=job)
            self.assertEqual(screen.finished(job)["status"], "interrupted")
            self.assertLess(time.monotonic() - began, 4)
            self.sent_next(screen)

    def test_next_waits_until_stopped(self) -> None:
        """第4回T09：中断した後も推論側が動いている間は、待っている次の生成を始めない"""
        with live(keep_busy=1.0, **SLOW) as screen:
            screen.start()
            first, second = screen.send("1つ目"), screen.send("2つ目")
            screen.until(lambda: screen.received("chat"))
            screen.run("jobs/cancel", job=first)
            self.assertTrue(screen.job(first)["stopping"])
            self.assertEqual(screen.job(second)["status"], "queued")
            self.assertEqual(screen.run("jobs/cancel", job=first)["status"], "already")
            screen.behave()
            self.assertEqual(screen.finished(second)["status"], "done")
            self.assertEqual(screen.job(first)["status"], "interrupted")
            self.assertEqual(spoken(screen.received("chat")[-1]), [("user", "2つ目")])

    def test_never_stops(self) -> None:
        """第4回T09：中断しても止まらなければ、次の生成を許さず、起動し直すよう案内する"""
        with live(waits={"interrupt": 0.8}, **SLOW) as screen:
            screen.start()
            job = screen.send("1つ目")
            screen.until(lambda: screen.received("chat"))
            screen.behave(slot_stuck=True, **SLOW)
            screen.run("jobs/cancel", job=job)
            self.assertEqual(screen.finished(job)["code"], "REPLY_STUCK")
            failure = screen.failure
            assert failure is not None
            self.assertEqual(failure["code"], "AI_INTERRUPT")
            self.assertIn("次の生成は始めていません", failure["remedies"][0])
            self.assertIn(
                "起動すると実行できます", screen.refused("jobs/submit", **screen.question("次")).message
            )
            screen.behave()
            screen.run("ai/recover", action="retry")
            screen.until(lambda: screen.chat["state"] == "ready")
            self.sent_next(screen)

    def test_end_while_writing(self) -> None:
        """第4回T09：返答の途中のAI終了は、確かめてから行う。待っている質問も取り消す"""
        with live(**SLOW) as screen:
            screen.start()
            first, second = screen.send("1つ目"), screen.send("2つ目")
            self.assertEqual(screen.refused("ai/end", service="chat").code, "BUSY")
            self.assertEqual(screen.chat["state"], "busy")
            screen.end(interrupt=True)
            self.assertEqual(screen.chat["label"], "停止中")
            self.assertEqual(screen.job(first)["status"], "interrupted")
            self.assertEqual(screen.job(second)["status"], "cancelled")
            self.assertFalse(screen.runtime.backend.server.alive)
            # 会話は、起動し直しても続けられる
            self.assertEqual(len(screen.messages), 3)


if __name__ == "__main__":
    unittest.main()
