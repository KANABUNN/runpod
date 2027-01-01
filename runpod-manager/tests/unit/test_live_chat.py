"""実モデル用の画面：会話の履歴、詳細設定、再送、返答の受け取り。"""

import threading
import unittest
from typing import Any

from runpod_manager.core.manager import CommandError
from tests.live import live, png, spoken

SLOW = {"piece_seconds": 0.05}


class Conversations(unittest.TestCase):
    def test_five_turns(self) -> None:
        """第4回T04：日本語で5往復し、途中の基本指示の変更は次の返答から効く。重複はない"""
        with live() as screen:
            screen.start()
            plan = [
                ("", "旅行の計画を立てたいです。"),
                ("", "行き先は京都にします。"),
                ("敬語で、短く答えてください。", "やはり、行き先は奈良に変えます。"),
                ("子どもにも分かる言葉で答えてください。", "予算は3万円です。"),
                ("", "ここまでの条件をまとめてください。"),
            ]
            history: list[tuple[str, str]] = []
            for system, message in plan:
                job = screen.ask(message, system=system)
                self.assertEqual(job["status"], "done")
                sent = spoken(screen.received("chat")[-1])
                first = [("system", system)] if system else []
                self.assertEqual(sent, [*first, *history, ("user", message)])
                history += [("user", message), ("assistant", screen.reply(job["id"])["text"])]
            shown = [(m["role"], m["text"]) for m in screen.messages]
            self.assertEqual(shown, history)
            self.assertEqual(len(screen.received("chat")), 5)

    def test_new_conversation(self) -> None:
        """第4回T04：「新しい会話」で履歴と画像が消え、次の質問には混ざらない"""
        with live() as screen:
            screen.start()
            screen.ask_with("何色ですか", ("赤.png", png((220, 30, 30))))
            before = screen.state["workspace"]["conversation"]
            self.assertEqual(screen.state["workspace"]["images"]["count"], 1)
            # 前の会話を表示したままの画面からは、いまの会話を消せない
            self.assertEqual(screen.run("chat/new", conversation="ほかの会話")["status"], "already")
            self.assertEqual(len(screen.messages), 2)
            self.assertEqual(screen.run("chat/new", conversation=before)["status"], "accepted")
            workspace = screen.state["workspace"]
            self.assertEqual(workspace["messages"], [])
            self.assertEqual(workspace["images"], {"count": 0, "bytes": 0})
            self.assertNotEqual(workspace["conversation"], before)
            self.assertEqual(screen.runtime.backend.engine.image_bytes(), 0)
            screen.ask("はじめまして")
            [asked] = screen.received("chat")[-1]["messages"]
            self.assertEqual((asked["text"], asked["images"]), ("はじめまして", []))
            # 前の会話を表示したままの画面からは、送れない
            old = screen.question("前の続きです") | {"conversation": before}
            self.assertEqual(screen.refused("jobs/submit", **old).code, "CONVERSATION_CHANGED")

    def test_new_conversation_while_writing(self) -> None:
        """第4回T04：返答の途中では、新しい会話を始めずに理由を伝える"""
        with live(**SLOW) as screen:
            screen.start()
            job = screen.send("こんにちは")
            refused = screen.refused(
                "chat/new", conversation=screen.state["workspace"]["conversation"]
            )
            self.assertEqual(refused.code, "BUSY")
            self.assertEqual(screen.finished(job)["status"], "done")


class Settings(unittest.TestCase):
    def test_values_reach_the_server(self) -> None:
        """第4回T05：詳細設定は入力した値のまま届く。0も、初期値に置き換わらない"""
        with live() as screen:
            screen.start()
            screen.ask("初期値で")
            screen.ask("変えた値で", temperature=0, top_p=0.01, top_k=0, max_tokens=64)
            screen.ask("上限で", temperature=2, top_p=1, top_k=500)
            sent = [row["settings"] for row in screen.received("chat")]
            names = ("temperature", "top_p", "top_k", "max_tokens")
            self.assertEqual(
                [tuple(row[name] for name in names) for row in sent],
                [(1, 0.95, 64, 2048), (0, 0.01, 0, 64), (2, 1, 500, 2048)],
            )
            for row in sent:
                self.assertEqual((row["model"], row["stream"]), ("gemma4-local", True))
            # 変更した件数を、記録に残す（入力文は残さない）
            logs = str(screen.logs)
            self.assertIn("詳細設定の変更 4件", logs)
            self.assertNotIn("変えた値で", logs)

    def test_out_of_range(self) -> None:
        """第4回T05：範囲外、両方空、長すぎる入力は、直す欄と理由を返し、推論サーバーへ送らない"""
        with live() as screen:
            screen.start()
            for values, field in (
                ({"temperature": 2.1}, "temperature"),
                ({"temperature": -0.1}, "temperature"),
                ({"top_p": 0}, "top_p"),
                ({"top_k": 1.5}, "top_k"),
                ({"top_k": 501}, "top_k"),
                ({"max_tokens": 63}, "max_tokens"),
                ({"max_tokens": 8193}, "max_tokens"),
                ({"max_tokens": None}, "max_tokens"),
                ({"max_tokens": "64"}, "max_tokens"),
                ({"message": "あ" * 4001}, "message"),
                ({"system": "あ" * 1001}, "system"),
                ({"message": ""}, "message"),
                ({"message": " \n　"}, "message"),
            ):
                with self.subTest(values):
                    question = screen.question("こんにちは")
                    question["params"] |= values
                    refused = screen.refused("jobs/submit", **question)
                    self.assertEqual((refused.status, refused.field), (400, field))
            self.assertEqual(screen.received("count") + screen.received("chat"), [])
            self.assertEqual(screen.messages, [])
            # 断られた番号は、受け付けたことになっていない。直せば、同じ番号で送れる
            self.assertEqual(screen.ask("あ" * 4000, system="い" * 1000)["status"], "done")

    def test_context_limit(self) -> None:
        """第4回T05：文脈枠を超えるときは、数字と直し方を伝えて送らない。案内どおりにすれば送れる"""
        with live() as screen:
            screen.start()
            refused = screen.refused("jobs/submit", **screen.question("短い質問", max_tokens=8192))
            self.assertEqual((refused.code, refused.field), ("INVALID_INPUT", "max_tokens"))
            for word in ("8,192トークン", "返答の長さの上限", "以下に下げる", "自動で削ることはありません"):
                self.assertIn(word, refused.message)
            self.assertEqual(screen.received("chat"), [])
            # 数えた量と上限の合計が、文脈枠にちょうど収まるところまで送れる
            room = 8192 - screen.received("count")[-1]["tokens"]
            self.assertIn(f"{room:,}以下に下げる", refused.message)
            over = screen.refused(
                "jobs/submit", **screen.question("短い質問", max_tokens=room + 1)
            )
            self.assertEqual(over.field, "max_tokens")
            self.assertEqual(screen.ask("短い質問", max_tokens=room)["status"], "done")

    def test_context_limit_with_history_and_images(self) -> None:
        """第4回T05：履歴や画像で一杯になったら、画像を減らすか新しい会話を始めるよう案内する"""
        with live() as screen:
            screen.start()
            screen.ask_with("何色ですか", ("赤.png", png((220, 30, 30))))
            screen.behave(extra_tokens=8100)
            refused = screen.refused("jobs/submit", **screen.question("続けて"))
            self.assertIsNone(refused.field)  # 返答の上限を下げても、もう収まらない
            self.assertIn("添える画像を減らす", refused.message)
            self.assertIn("「新しい会話」", refused.message)
            self.assertNotIn("以下に下げる", refused.message)
            # 断っても、履歴も画像もそのまま残る
            self.assertEqual(len(screen.messages), 2)
            self.assertEqual(screen.state["workspace"]["images"]["count"], 1)

    def test_count_unavailable(self) -> None:
        """第4回T05：数えられなければ、収まるとみなして送ることはしない"""
        with live(count="refuse") as screen:
            screen.start()
            refused = screen.refused("jobs/submit", **screen.question("こんにちは"))
            self.assertEqual(refused.code, "NOT_READABLE")
            self.assertEqual(screen.received("chat"), [])
            self.assertEqual(screen.messages, [])


class Requests(unittest.TestCase):
    def test_same_request_again(self) -> None:
        """第4回T08：同じ依頼の再送には元のジョブを返し、生成は1度だけ。内容が違えば断る"""
        with live() as screen:
            screen.start()
            question = screen.question("こんにちは")
            first = screen.run("jobs/submit", **question)
            self.assertEqual(first["status"], "accepted")
            self.assertEqual(screen.finished(first["data"]["job"])["status"], "done")
            for _ in range(3):
                again = screen.run("jobs/submit", **question)
                self.assertEqual((again["status"], again["data"]), ("already", first["data"]))
            for change in ({"message": "さようなら"}, {"temperature": 0.5}, {"system": "短く"}):
                changed = question | {"params": {**question["params"], **change}}
                self.assertEqual(screen.refused("jobs/submit", **changed).code, "REQUEST_CHANGED")
            self.assertEqual(len(screen.received("chat")), 1)
            # 新しい会話を始めた後に、遅れて届いた再送でも、生成しない
            screen.run("chat/new", conversation=screen.state["workspace"]["conversation"])
            self.assertEqual(screen.run("jobs/submit", **question)["data"], first["data"])
            self.assertEqual(screen.messages, [])
            self.assertEqual(len(screen.received("chat")), 1)

    def test_pressed_many_times(self) -> None:
        """第4回T08：数えている間に同じ依頼が重なって届いても、受け付けるのは1件だけ"""
        with live(count_seconds=0.3) as screen:
            screen.start()
            question = screen.question("こんにちは")
            answers: list[Any] = []

            def press() -> None:
                try:
                    answers.append(screen.run("jobs/submit", **question))
                except CommandError as error:
                    answers.append(error)

            presses = [threading.Thread(target=press) for _ in range(5)]
            for thread in presses:
                thread.start()
            for thread in presses:
                thread.join()
            self.assertEqual(
                sorted(answer["status"] for answer in answers), ["accepted", *["already"] * 4]
            )
            [job] = {answer["data"]["job"] for answer in answers}
            screen.finished(job)
            self.assertEqual(len(screen.received("chat")), 1)

    def test_one_at_a_time(self) -> None:
        """第4回T08：生成は1件ずつ。待てるのは次の1件までで、履歴は返答が終わってから加わる"""
        with live(**SLOW) as screen:
            screen.start()
            first, second = screen.send("1つ目"), screen.send("2つ目")
            self.assertEqual(screen.job(second)["status"], "queued")
            refused = screen.refused("jobs/submit", **screen.question("3つ目"))
            self.assertEqual(refused.code, "QUEUE_FULL")
            self.assertEqual(screen.finished(second)["status"], "done")
            self.assertEqual(screen.job(first)["status"], "done")
            one, two = screen.received("chat")
            self.assertEqual(spoken(one), [("user", "1つ目")])
            self.assertEqual(
                spoken(two),
                [("user", "1つ目"), ("assistant", screen.reply(first)["text"]), ("user", "2つ目")],
            )

    def test_cancel_waiting(self) -> None:
        """第4回T08：待っている質問の取り消しは、生成中の返答に影響しない"""
        with live(**SLOW) as screen:
            screen.start()
            first, second = screen.send("1つ目"), screen.send("2つ目")
            self.assertIn("取り消しました", screen.run("jobs/cancel", job=second)["message"])
            self.assertEqual(screen.job(second)["status"], "cancelled")
            self.assertEqual(screen.finished(first)["status"], "done")
            self.assertEqual(len(screen.received("chat")), 1)

    def test_old_screens(self) -> None:
        """第4回T02：前の起動で開いたままの画面や、識別番号のない操作は行わない"""
        with live() as screen:
            screen.start()
            question = screen.question("こんにちは")
            conversation = {"conversation": question["conversation"]}
            for command, payload in (
                ("jobs/submit", question),
                ("ai/end", {"service": "chat"}),
                ("chat/new", conversation),
                ("jobs/cancel", {"job": "job-1"}),
            ):
                with self.subTest(command):
                    self.assertEqual(
                        screen.refused(command, **payload, instance="前の起動").code, "RESET"
                    )
                    with self.assertRaisesRegex(CommandError, "instance の指定がありません"):
                        screen.api.command(command, payload)
            self.assertEqual(screen.chat["state"], "ready")
            self.assertEqual(screen.received("chat"), [])


if __name__ == "__main__":
    unittest.main()
