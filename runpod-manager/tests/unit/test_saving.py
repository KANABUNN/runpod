"""手元への保存を、いつ「手元に保存済み」とするかの確認。

画面へ渡した内容と、いまの内容が同じときだけ保存済みにする。書き終えたと確かめられないものと、
渡した後に更新されたものは、停止前の警告と自動停止の保留の対象に残す。
"""

import io
import unittest
import zipfile
from typing import Any

from tests.support import MINUTE, Demo, evacuation_request, stop_request

IDLE_STOP = 17 * MINUTE + 30  # 予告（15分）と停止（さらに2分）の時刻を過ぎるまで


class SavingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.demo = Demo()

    def talk(self, message: str) -> str:
        """会話を1往復し、会話履歴のIDを返す。"""
        self.demo.submit("chat", message=message, images=[])
        self.demo.wait(6)
        [history] = self.demo.files(kind="conversation")
        return history["id"]

    def picture(self) -> str:
        """画像を1つ作り、そのIDを返す。画像AIが利用可能な状態で終わる。"""
        self.demo.start("image")
        self.demo.submit("image")
        self.demo.wait(20)
        return self.demo.files(kind="output")[-1]["id"]

    def picture_and_chat(self) -> tuple[str, str]:
        """画像と会話履歴が1つずつあり、会話AIが利用可能な状態。"""
        picture = self.picture()
        self.demo.run("ai/start", service="chat", confirm_stop="image")
        self.demo.wait(12)
        return picture, self.talk("最初の質問")

    def mark(self, seen: dict[str, Any], file_id: str, *, needed: bool) -> None:
        """`seen` を表示している画面で、「保存不要にする」か「未保存に戻す」を選ぶ。"""
        self.demo.run("files/evacuation", **evacuation_request(seen, file_id, needed=needed))

    def evacuation(self, file_id: str) -> str:
        [file] = self.demo.files(id=file_id)
        return file["evacuation"]

    def holds(self) -> list[str]:
        return [hold["code"] for hold in self.demo.state["idle"]["current_holds"]]


class Written(SavingTest):
    """書き終えたことを確かめた、という知らせが届いた場合。"""

    def test_reported_case(self) -> None:
        """保存01：受け取ってから完了を知らせるまでに増えた会話は、未保存に残って自動停止を止める（依頼書の再現試験）"""
        demo = self.demo
        demo.start("chat")
        demo.idle_rules()
        demo.submit("chat", message="最初の確認", images=[])
        demo.wait(6)
        [history] = demo.state["unsaved"]
        demo.submit("chat", message="履歴の追記テスト", images=[])
        demo.wait(1.45)
        transfer = demo.export(history)
        demo.wait(1.70)
        old = demo.api.export(transfer).data
        demo.wait(0.10)
        new = demo.api.file(history).data
        self.assertEqual((len(old), len(new)), (515, 1025))

        demo.run("files/saved", transfer=transfer)
        self.assertEqual(demo.state["unsaved"], [history])
        self.assertEqual(demo.state["idle"]["phase"], "held")
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertEqual(demo.state["unsaved"], [history])
        self.assertEqual(demo.api.file(history).data, new)

    def test_saved_when_the_content_is_unchanged(self) -> None:
        """保存02：渡した内容が変わっていなければ、書き終えた知らせで保存済みになり、保留が外れる"""
        demo = self.demo
        picture = self.picture()
        transfer, data = demo.receive(picture)
        self.assertEqual(data, demo.api.file(picture).data)
        self.assertEqual(self.evacuation(picture), "unsaved")
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(self.evacuation(picture), "saved")
        self.assertEqual((demo.state["unsaved"], self.holds()), ([], []))
        [entry] = [e for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertEqual(entry["result"], "success")
        self.assertIn("手元に保存しました", entry["message"])

    def test_not_before_the_content_was_delivered(self) -> None:
        """保存02：中身を渡していない保存について、「保存できた」という知らせは受け付けない"""
        demo = self.demo
        picture = self.picture()
        transfer = demo.export(picture)
        for ready in (False, True):
            with self.subTest(ready=ready):
                self.assertEqual(demo.state["transfers"][0]["ready"], ready)
                for result in ("files/saved", "files/unconfirmed"):
                    self.assertEqual(demo.refused(result, transfer=transfer).code, "NOT_READY")
            demo.wait(2)
        self.assertEqual(self.evacuation(picture), "unsaved")

    def test_one_transfer_always_delivers_the_same_content(self) -> None:
        """保存05：同じ保存を読み直しても、最初に渡した内容が届く。照合する版も変わらない"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        transfer, first = demo.receive(history)
        self.talk("次の質問")
        self.assertEqual(demo.api.export(transfer).data, first)
        self.assertNotEqual(demo.api.file(history).data, first)
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(self.evacuation(history), "unsaved")

    def test_update_before_the_delivery_is_included(self) -> None:
        """保存05：保存を始めた後でも、渡す前に増えた分は一緒に渡るので、保存済みになる"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        demo.submit("chat", message="次の質問", images=[])
        demo.wait(3)
        transfer = demo.export(history)
        demo.wait(3)
        data = demo.api.export(transfer).data
        self.assertIn("次の質問".encode(), data)
        self.assertEqual(data, demo.api.file(history).data)
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(self.evacuation(history), "saved")

    def test_log_says_that_the_copy_is_older(self) -> None:
        """保存05：更新されて保存済みにしなかったときは、手元にあるのが更新前の内容だと知らせる"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        transfer, _ = demo.receive(history)
        self.talk("次の質問")
        demo.run("files/saved", transfer=transfer)
        [entry] = [e for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertIn("保存している間に更新されました", entry["message"])
        self.assertIn("更新前の内容", entry["message"])
        self.assertNotEqual(entry["result"], "success")

    def test_only_the_updated_part_of_a_zip_stays_unsaved(self) -> None:
        """保存06：ZIPでまとめて保存している間に会話が増えたら、会話履歴だけを未保存に残す"""
        demo = self.demo
        picture, history = self.picture_and_chat()
        before = demo.api.file(history).data
        transfer, data = demo.receive(picture, history)
        self.talk("次の質問")
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(self.evacuation(picture), "saved")
        self.assertEqual(self.evacuation(history), "unsaved")
        self.assertEqual(demo.state["unsaved"], [history])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            [name] = [name for name in archive.namelist() if name.endswith(".md")]
            self.assertEqual(archive.read(name), before)
        results = [e["result"] for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertEqual(sorted(results), ["info", "success"])

    def test_latest_content_can_be_saved_again(self) -> None:
        """保存07：最新の会話履歴を保存し直すと保存済みになり、自動停止の数え直しが始まる"""
        demo = self.demo
        demo.start("chat")
        demo.idle_rules()
        history = self.talk("最初の質問")
        transfer, _ = demo.receive(history)
        self.talk("次の質問")
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(demo.state["idle"]["phase"], "held")

        transfer, data = demo.receive(history)
        self.assertEqual(data, demo.api.file(history).data)
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(demo.state["unsaved"], [])
        self.assertEqual(demo.state["idle"]["phase"], "counting")
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_old_notice_does_not_reach_a_new_session(self) -> None:
        """保存02：デモの初期化や2回目の知らせで、別の保存を「保存済み」と取り違えない"""
        demo = self.demo
        transfer, _ = demo.receive(self.picture())
        demo.run("demo/reset")
        picture = self.picture()
        current, _ = demo.receive(picture)
        self.assertEqual(demo.refused("files/saved", transfer=transfer).code, "NOT_READY")
        self.assertEqual(self.evacuation(picture), "unsaved")
        demo.run("files/saved", transfer=current)
        self.assertEqual(demo.refused("files/saved", transfer=current).code, "NOT_READY")
        self.assertEqual(self.evacuation(picture), "saved")


class NotWritten(SavingTest):
    """書き込めなかった場合と、書き終えたかどうかが分からない場合。"""

    def test_failure_keeps_the_protection(self) -> None:
        """保存04：書き込めなかったら未保存のまま残し、保留を続ける。もう一度保存できる"""
        demo = self.demo
        picture = self.picture()
        for received in (False, True):
            with self.subTest(received=received):
                if received:
                    transfer, _ = demo.receive(picture)
                else:
                    transfer = demo.export(picture)
                demo.run("files/failed", transfer=transfer)
                self.assertEqual(demo.state["transfers"], [])
                self.assertEqual(self.evacuation(picture), "unsaved")
                self.assertEqual(self.holds(), ["unsaved"])
                self.assertEqual(demo.logs[0]["result"], "failed")
                self.assertIn("保存できませんでした", demo.logs[0]["message"])
        demo.save(picture)
        self.assertEqual(self.evacuation(picture), "saved")

    def test_saving_again_over_the_old_copy(self) -> None:
        """保存04：保存済みのものを保存し直して失敗したら、前の控えも残っていないとみなし、未保存に戻す"""
        demo = self.demo
        picture = self.picture()
        demo.save(picture)
        self.assertEqual(self.evacuation(picture), "saved")
        transfer, _ = demo.receive(picture)
        self.assertEqual(self.evacuation(picture), "unsaved")
        demo.run("files/failed", transfer=transfer)
        self.assertEqual(self.evacuation(picture), "unsaved")
        self.assertEqual(self.holds(), ["unsaved"])

    def test_handed_over_but_not_confirmed(self) -> None:
        """保存10：書き終えたことを確かめられなければ「保存未確認」とし、未保存と同じように守る"""
        demo = self.demo
        demo.idle_rules()
        picture = self.picture()
        transfer, _ = demo.receive(picture)
        demo.run("files/unconfirmed", transfer=transfer)
        self.assertEqual(self.evacuation(picture), "unconfirmed")
        self.assertEqual(demo.state["unsaved"], [picture])
        self.assertIn("この画面では確認できません", demo.logs[0]["message"])
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertEqual(self.evacuation(picture), "unconfirmed")
        # あらためて書き終えたことを確かめられれば、保存済みになる
        demo.save(picture)
        self.assertEqual(self.evacuation(picture), "saved")
        self.assertEqual(demo.state["idle"]["phase"], "counting")

    def test_no_answer_after_the_delivery(self) -> None:
        """保存10：渡した後に知らせが途絶えたら（タブを閉じた、通信が切れた）、保存未確認として守る"""
        demo = self.demo
        demo.idle_rules()
        picture = self.picture()
        transfer, _ = demo.receive(picture)
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["transfers"], [])
        self.assertEqual(self.evacuation(picture), "unconfirmed")
        self.assertEqual(demo.state["pod"]["state"], "running")
        self.assertEqual(demo.refused("files/saved", transfer=transfer).code, "NOT_READY")
        [entry] = [e for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertIn("確認できませんでした", entry["message"])

    def test_monitor_lost_while_saving(self) -> None:
        """保存10：渡した後にPodとの接続が切れたら、書き終えた知らせも受け付けず、再接続しても保存済みにしない"""
        demo = self.demo
        picture = self.picture()
        transfer, _ = demo.receive(picture)
        demo.run("demo/disconnect")
        for result in ("files/saved", "files/unconfirmed", "files/failed"):
            self.assertEqual(demo.refused(result, transfer=transfer).code, "NOT_ALLOWED")
        demo.run("monitor/reconnect")
        self.assertEqual(self.evacuation(picture), "unsaved")
        demo.wait(60)
        self.assertEqual(demo.state["transfers"], [])
        self.assertEqual(self.evacuation(picture), "unconfirmed")
        self.assertEqual(self.holds(), ["unconfirmed"])

    def test_nothing_was_delivered(self) -> None:
        """保存10：受け取りに来ないまま取り下げたものは、渡していないので未保存のままにする"""
        demo = self.demo
        picture = self.picture()
        demo.export(picture)
        demo.wait(60)
        self.assertEqual(demo.state["transfers"], [])
        self.assertEqual(self.evacuation(picture), "unsaved")

    def test_update_makes_unconfirmed_files_unsaved(self) -> None:
        """保存10：保存未確認の会話が増えたら、増えた分は渡してもいないので、未保存に戻す"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        transfer, _ = demo.receive(history)
        demo.run("files/unconfirmed", transfer=transfer)
        self.assertEqual(self.evacuation(history), "unconfirmed")
        self.talk("次の質問")
        self.assertEqual(self.evacuation(history), "unsaved")
        # 渡している途中で増えた場合も同じ
        transfer, _ = demo.receive(history)
        self.talk("最後の質問")
        demo.run("files/unconfirmed", transfer=transfer)
        self.assertEqual(self.evacuation(history), "unsaved")

    def test_prepared_state(self) -> None:
        """保存10：試験ツールの「保存未確認の成果物あり」で、保存未確認の状態を作れる"""
        demo = self.demo
        demo.run("demo/prepare", preset="unconfirmed")
        [file_id] = demo.state["unsaved"]
        self.assertEqual(self.evacuation(file_id), "unconfirmed")
        self.assertEqual(self.holds(), ["unconfirmed"])


class Stopping(SavingTest):
    """停止の確認と、自動停止の保留。"""

    def test_confirmation_is_not_reused_after_an_update(self) -> None:
        """保存08：停止を確認した後に同じ会話履歴が増えたら、前の確認では停止しない"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        seen = stop_request(demo.state)
        self.assertEqual(seen["acknowledged"], [{"id": history, "version": 1}])
        self.talk("次の質問")
        self.assertEqual(demo.state["unsaved"], [history])
        error = demo.refused("pod/stop", **seen)
        self.assertEqual(error.code, "UNSAVED_CHANGED")
        self.assertIn("確認した後に", error.message)
        self.assertEqual(demo.state["pod"]["state"], "running")
        # いまの一覧を確認し直せば、利用者の選択どおりに停止する
        demo.stop_pod()
        demo.wait(20)
        self.assertEqual(demo.state["pod"]["state"], "stopped")
        self.assertEqual(demo.files(area="temp"), [])

    def test_unconfirmed_files_need_the_confirmation(self) -> None:
        """保存08：保存未確認のものも停止の確認の対象にし、消えた件数を分けて記録する"""
        demo = self.demo
        picture, _ = self.picture_and_chat()
        transfer, _ = demo.receive(picture)
        demo.run("files/unconfirmed", transfer=transfer)
        seen = stop_request(demo.state)
        history_only = [item for item in seen["acknowledged"] if item["id"] != picture]
        for part in ([], history_only):
            error = demo.refused("pod/stop", **{**seen, "acknowledged": part})
            self.assertEqual(error.code, "UNSAVED_CHANGED")
        demo.stop_pod()
        demo.wait(20)
        self.assertIn("うち未保存 1件、保存未確認 1件", demo.logs[0]["message"])

    def test_confirmation_must_name_versions(self) -> None:
        """保存08：確認の一覧は、IDと版の組だけを受け付ける"""
        demo = self.demo
        picture = self.picture()
        for value in (
            picture,
            [picture],
            [{"id": picture}],
            [{"id": picture, "version": "1"}],
            [{"id": picture, "version": True}],
            [{"id": picture, "version": 1, "name": "a.png"}],
            [{"id": 1, "version": 1}],
        ):
            with self.subTest(value=value):
                error = demo.refused("pod/stop", instance=demo.instance, acknowledged=value)
                self.assertEqual(error.code, "INVALID_INPUT")
        self.assertEqual(demo.state["pod"]["state"], "running")

    def test_idle_stop_waits_for_both_kinds(self) -> None:
        """保存09：未保存と保存未確認のどちらでも自動停止を保留し、理由を分けて示す"""
        demo = self.demo
        demo.idle_rules()
        picture, history = self.picture_and_chat()
        transfer, _ = demo.receive(picture)
        demo.run("files/unconfirmed", transfer=transfer)
        self.assertEqual(self.holds(), ["unsaved", "unconfirmed"])
        labels = [hold["label"] for hold in demo.state["idle"]["current_holds"]]
        self.assertEqual(labels, ["未保存の成果物が1件あります", "保存未確認の成果物が1件あります"])
        demo.save(history)
        self.assertEqual(self.holds(), ["unconfirmed"])
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "running")
        # 保留の理由がすべてなくなると、0分から数えて停止する
        demo.save(picture)
        self.assertEqual(self.holds(), [])
        demo.wait(IDLE_STOP)
        self.assertEqual(demo.state["pod"]["state"], "stopped")


class Notices(SavingTest):
    """保存の結果のお知らせ。保存先で付けた名前は画面だけが知っている。"""

    def notices(self) -> list[str]:
        """サーバーから出す、保存についてのお知らせ。"""
        events = self.demo.state["events"]
        return [event["message"] for event in events if event["operation"] == "手元に保存"]

    def test_written_files_are_told_by_the_screen(self) -> None:
        """保存14：書き終えた知らせには、渡した後に更新されたファイルを返す。お知らせは画面に任せ、ログには残す"""
        demo = self.demo
        picture, history = self.picture_and_chat()
        transfer, _ = demo.receive(picture, history)
        self.talk("次の質問")
        self.assertEqual(demo.run("files/saved", transfer=transfer)["data"], {"updated": [history]})
        transfer, _ = demo.receive(history)
        self.assertEqual(demo.run("files/saved", transfer=transfer)["data"], {"updated": []})
        self.assertEqual(self.notices(), [])
        entries = [e for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertEqual([e["result"] for e in entries], ["success", "info", "success"])
        self.assertIn("名前を変えて保存した場合も、ここには元の名前を記録します", entries[0]["message"])

    def test_downloads_are_told_by_the_server(self) -> None:
        """保存14：ダウンロードに渡しただけのときは、画面も保存名を知らないので、これまでどおりサーバーから知らせる"""
        demo = self.demo
        picture, history = self.picture_and_chat()
        transfer, _ = demo.receive(picture, history)
        self.talk("次の質問")
        demo.run("files/unconfirmed", transfer=transfer)
        updated, handed_over = self.notices()
        self.assertIn("保存している間に更新されました", updated)
        self.assertIn("この画面では確認できません", handed_over)


class ChosenByTheUser(SavingTest):
    """利用者が自分で決めた扱い。"""

    def test_not_needed_is_respected(self) -> None:
        """保存11：「保存不要」にしたものは、これまでどおり警告も保留もせずに停止へ進む"""
        demo = self.demo
        for state in ("unsaved", "unconfirmed"):
            with self.subTest(state=state):
                demo.run("demo/prepare", preset=state)
                demo.idle_rules()
                [file_id] = demo.state["unsaved"]
                self.mark(demo.state, file_id, needed=False)
                self.assertEqual(self.evacuation(file_id), "not_needed")
                self.assertEqual((demo.state["unsaved"], self.holds()), ([], []))
                demo.run("pod/stop", instance=demo.instance, acknowledged=[])
                demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_not_needed_covers_only_the_content_seen(self) -> None:
        """保存11：「保存不要」にした会話履歴も、会話を続けて内容が増えたら未保存に戻る（これまでどおり）"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        self.mark(demo.state, history, needed=False)
        self.talk("次の質問")
        self.assertEqual(self.evacuation(history), "unsaved")

    def test_choice_made_while_saving_is_kept(self) -> None:
        """保存11：保存の途中で「保存不要」にしたら、保存できなくても、その選択を残す"""
        demo = self.demo
        picture = self.picture()
        for result, expected in (
            ("files/failed", "not_needed"),
            ("files/unconfirmed", "not_needed"),
            ("files/saved", "saved"),
        ):
            with self.subTest(result=result):
                transfer, _ = demo.receive(picture)
                self.mark(demo.state, picture, needed=False)
                demo.run(result, transfer=transfer)
                self.assertEqual(self.evacuation(picture), expected)

    def test_earlier_save_stays_in_the_log(self) -> None:
        """保存11：新しい内容を未保存に戻しても、前の版を保存できた記録は消さない"""
        demo = self.demo
        demo.start("chat")
        history = self.talk("最初の質問")
        demo.save(history)
        self.talk("次の質問")
        self.assertEqual(self.evacuation(history), "unsaved")
        saved = [e for e in demo.logs if e["operation"] == "手元に保存"]
        self.assertEqual([e["result"] for e in saved], ["success"])


if __name__ == "__main__":
    unittest.main()
