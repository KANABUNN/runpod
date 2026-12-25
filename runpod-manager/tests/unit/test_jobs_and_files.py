"""5つの用途の処理と、ファイルの持ち出し（合格条件 T07 の一部）。"""

import io
import json
import unittest
import wave
import zipfile

from tests.support import JOBS, Demo

EXPECTED = {
    "tts": ("audio", ".wav"),
    "image": ("image", ".png"),
    "music": ("audio", ".wav"),
    "score": ("score", ".musicxml"),
}


class Jobs(unittest.TestCase):
    def test_every_service_returns_a_labelled_demo_result(self) -> None:
        """T07：4つの用途がデモ結果を作り、名前にも「デモ結果」と入る"""
        for service, (media, suffix) in EXPECTED.items():
            with self.subTest(service=service):
                demo = Demo()
                demo.start(service)
                demo.submit(service)
                demo.wait(20)
                [output] = demo.files(kind="output")
                self.assertEqual(output["media"], media)
                self.assertEqual(output["evacuation"], "unsaved")
                self.assertTrue(output["name"].startswith("デモ結果_"))
                self.assertTrue(output["name"].endswith(suffix))
                self.assertGreater(len(demo.api.file(output["id"]).data), 500)

    def test_chat_in_japanese_with_an_image(self) -> None:
        """T07：日本語の会話と画像の添付ができ、返事がデモだと分かる"""
        demo = Demo()
        demo.start("chat")
        images = [{"name": "旅行の写真（１）.jpg", "size": 2048}]
        demo.submit("chat", message="この画像を説明してください。", images=images)
        demo.wait(10)
        question, answer = demo.state["workspace"]["messages"]
        self.assertEqual(question["attachments"], images)
        self.assertEqual(answer["state"], "done")
        self.assertIn("デモ", answer["text"])
        self.assertIn("旅行の写真（１）.jpg", answer["text"])

    def test_same_request_is_accepted_once(self) -> None:
        """送信ボタンの連打や再送で、同じ処理を2回受け付けない"""
        demo = Demo()
        demo.start("tts")
        request = {"service": "tts", "params": JOBS["tts"], "request_id": "same"}
        self.assertEqual(demo.run("jobs/submit", **request)["status"], "accepted")
        self.assertEqual(demo.run("jobs/submit", **request)["status"], "already")
        self.assertEqual(demo.state["queue"], {"running": 1, "waiting": 0})

    def test_invalid_inputs_are_refused(self) -> None:
        """入力漏れ、長すぎる文章、選択肢にない値、余分な項目は受け付けない"""
        cases = {
            "chat": [
                {"message": "", "images": []},
                {"message": "あ" * 4001, "images": []},
                {"message": "a", "images": [{"name": "a.png", "size": 1}] * 5},
                {"message": "a", "images": [], "command": "rm -rf /"},
            ],
            "tts": [{**JOBS["tts"], "text": " "}, {**JOBS["tts"], "voice": "unknown"}],
            "image": [
                {**JOBS["image"], "size": "9999"},
                {"mode": "edit", "prompt": "空を青く"},
                {"mode": "other"},
            ],
            "music": [{"description": "", "lyrics": ""}, {"description": 1}],
            "score": [{}, {"source": "録音.wav"}],
        }
        for service, payloads in cases.items():
            demo = Demo()
            demo.start(service)
            for params in payloads:
                with self.subTest(service=service, params=str(params)[:40]):
                    error = demo.refused(
                        "jobs/submit", service=service, params=params, request_id="r"
                    )
                    self.assertEqual(error.code, "INVALID_INPUT")
            self.assertEqual(demo.state["jobs"], [])

    def test_demo_audio_and_score_are_readable(self) -> None:
        """見本の音声と譜面が壊れていない"""
        demo = Demo()
        demo.start("music")
        demo.submit("music")
        demo.wait(20)
        [song] = demo.files(kind="output")
        with wave.open(io.BytesIO(demo.api.file(song["id"]).data)) as audio:
            self.assertGreater(audio.getnframes() / audio.getframerate(), 3)
        demo = Demo()
        demo.start("score")
        demo.submit("score")
        demo.wait(20)
        [score] = demo.files(kind="output")
        for measure in score["preview"]["measures"]:
            self.assertEqual(sum(note["length"] for note in measure["notes"]), 8)


class Files(unittest.TestCase):
    def setUp(self) -> None:
        self.demo = Demo()
        self.demo.start("image")
        self.demo.submit("image")
        self.demo.submit("image")
        self.demo.wait(40)
        self.outputs = self.demo.state["unsaved"]
        self.assertEqual(len(self.outputs), 2)

    def test_saved_only_after_the_browser_received_it(self) -> None:
        """転送を始めただけでは「保存済み」にしない"""
        demo = self.demo
        transfer = demo.run("files/export", files=self.outputs[:1])["data"]["transfer"]
        self.assertEqual(demo.refused("files/saved", transfer=transfer).code, "NOT_READY")
        demo.wait(2)
        self.assertEqual(demo.state["unsaved"], self.outputs)
        content = demo.api.export(transfer)
        self.assertTrue(content.data.startswith(b"\x89PNG"))
        demo.run("files/saved", transfer=transfer)
        self.assertEqual(demo.state["unsaved"], self.outputs[1:])

    def test_unreceived_transfer_expires_as_unsaved(self) -> None:
        """画面が受け取りに来なかった転送は取り下げ、ファイルは未保存のまま残す"""
        demo = self.demo
        demo.run("files/export", files=self.outputs)
        demo.wait(60)
        self.assertEqual(demo.state["transfers"], [])
        self.assertEqual(demo.state["unsaved"], self.outputs)

    def test_several_files_are_zipped_with_japanese_names(self) -> None:
        """複数選ぶと1つのZIPになり、日本語のファイル名を保つ"""
        demo = self.demo
        transfer = demo.run("files/export", files=self.outputs)["data"]["transfer"]
        demo.wait(2)
        content = demo.api.export(transfer)
        self.assertTrue(content.name.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(content.data)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                sorted(archive.namelist()), sorted(f["name"] for f in demo.files(kind="output"))
            )

    def test_only_temporary_outputs_can_be_exported(self) -> None:
        """永続領域の項目、選んだ元ファイル、存在しないIDは持ち出しの対象にしない"""
        demo = self.demo
        source = demo.run("files/register", name="元の写真.jpg", size=10)["data"]["file"]
        for file_id in ("model-chat", source):
            self.assertEqual(demo.refused("files/export", files=[file_id]).code, "NOT_EXPORTABLE")
        self.assertEqual(demo.refused("files/export", files=["../secret"]).code, "NOT_FOUND")
        self.assertEqual(demo.refused("files/export", files=[]).code, "NOTHING_SELECTED")

    def test_chosen_file_is_listed_without_its_content(self) -> None:
        """T07：日本語のファイル名を選べる。受け取るのは名前とサイズだけ"""
        demo = self.demo
        name = "議事録　2026年1月（最終版）.docx"
        demo.run("files/register", name=name, size=123_456)
        [chosen] = demo.files(kind="input")
        self.assertEqual(chosen["name"], name)
        self.assertEqual(chosen["evacuation"], "local_original")
        self.assertNotIn(chosen["id"], demo.state["unsaved"])
        self.assertEqual(demo.refused("files/register", name=name, size=1, data="...").status, 400)

    def test_paths_are_refused_as_file_names(self) -> None:
        """ファイル名に、フォルダーをたどる指定を使えない"""
        for name in ("../a.txt", "C:\\a.txt", "/etc/passwd", "a\0.txt", "", " ", "あ" * 256):
            with self.subTest(name=name[:12]):
                self.assertEqual(
                    self.demo.refused("files/register", name=name, size=1).code, "INVALID_INPUT"
                )

    def test_growing_conversation_becomes_unsaved_again(self) -> None:
        """会話履歴は、続きを話すと未保存に戻る"""
        demo = Demo()
        demo.start("chat")
        demo.submit("chat")
        demo.wait(5)
        [history] = demo.state["unsaved"]
        demo.save(history)
        self.assertEqual(demo.state["unsaved"], [])
        demo.submit("chat")
        demo.wait(5)
        self.assertEqual(demo.state["unsaved"], [history])


class Storage(unittest.TestCase):
    def test_free_quota_is_unknown_without_account_total(self) -> None:
        """アカウント全体の使用量が分からなければ、無料枠の残りは「不明」"""
        demo = Demo()
        storage = demo.state["storage"]
        self.assertIsNone(storage["free_quota_left_gb"])
        self.assertEqual(storage["free_quota_gb"], 100)
        self.assertEqual(storage["temp_total_gb"], 70)
        self.assertGreater(storage["temp_free_gb"], 0)
        demo.run("demo/account-usage", known=True)
        storage = demo.state["storage"]
        self.assertAlmostEqual(
            storage["free_quota_left_gb"], 100 - storage["account_used_gb"], places=6
        )

    def test_state_is_plain_json(self) -> None:
        """画面へ渡すデータは、そのままJSONにできる"""
        for preset in Demo().api.meta()["presets"]:
            demo = Demo()
            demo.run("demo/prepare", preset=preset["id"])
            json.dumps(demo.state, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
