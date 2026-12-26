"""手元への保存を、いつ「手元に保存済み」とするかを、実際のChromeで確かめる。

保存先を選ぶ画面だけを差し替え（`Screen.choose_places`）、書き込みと、その後の確認は
Chromeの本物の機能で行う。取り消しの試験では、選ぶ画面も本物を使う。
"""

import io
import json
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from runpod_manager.backend.simulated.content import MIME
from tests.e2e.screen import BrowserTest, Screen
from tests.support import evacuation_request, export_request, stop_request

# 保存先を選ぶ画面を開いたままにする。choose() を呼ぶと、選び終える
HOLD_PICKER = """
(() => {
  const real = window.showSaveFilePicker;
  const gate = new Promise((resolve) => { window.choose = resolve; });
  window.asked = 0;
  window.showSaveFilePicker = async (options) => {
    window.asked += 1;
    const handle = await real(options);
    await gate;
    return handle;
  };
})()
"""

# 書き込みの途中で、Chromeが返すものと同じ種類のエラーを起こす
_FAIL = "%s.prototype.%s = async () => { throw new DOMException('', '%s'); }; null"

# エラーを出さずに、途中までしか書かない
_CUT_SHORT = """
(() => {
  const { write } = FileSystemWritableFileStream.prototype;
  FileSystemWritableFileStream.prototype.write = function (blob) {
    return write.call(this, blob.slice(0, 10));
  };
})()
"""

# 決めた通信を失敗させる。`arrives` なら、サーバーへは届いたうえで、応答の途中で切れる
_CUT_OFF = """
(() => {
  const [path, arrives] = %s;
  const real = window.fetch;
  window.fetch = async (url, options) => {
    if (!String(url).startsWith(path)) return real(url, options);
    if (!arrives) throw new TypeError('Failed to fetch');
    await real(url, options);
    return new Response(new ReadableStream({
      start(body) {
        body.enqueue(new Uint8Array(10));
        body.error(new TypeError('network error'));
      },
    }));
  };
})()
"""

NO_PICKER = {
    "機能がない": "window.showSaveFilePicker = undefined",
    "許可されていない": "window.showSaveFilePicker = async () => {"
    " throw new DOMException('Not allowed', 'NotAllowedError'); }; null",
}


class SavingTest(BrowserTest):
    _requests = 0

    def submit(self, service: str, seconds: int, **params: Any) -> dict[str, Any]:
        """1件を実行し、終わるところまで進める。保存の受付の期限（30秒）は過ぎないようにする。"""
        type(self)._requests += 1
        self.server.post(
            "jobs/submit", service=service, params=params, request_id=f"saving-{self._requests}"
        )
        state = self.server.post("demo/advance", seconds=seconds)["state"]
        self.assertEqual(state["queue"], {"running": 0, "waiting": 0})
        return state

    def talk(self, message: str) -> None:
        self.screen.caught_up(self.talk_elsewhere(message))

    def talk_elsewhere(self, message: str) -> dict[str, Any]:
        """ほかの画面で会話が進んだことにする。この画面に届いたかどうかは問わない。"""
        return self.submit("chat", 5, message=message, images=[])

    def picture(self) -> None:
        self.screen.caught_up(
            self.submit("image", 16, mode="new", prompt="夕焼けの海", size="square")
        )

    def deliver(self, file_id: str, result: str) -> None:
        """画面を通さずに保存し、結果を知らせる。"""
        request = export_request(self.screen.state, file_id)
        transfer = self.server.post("files/export", **request)["data"]["transfer"]
        self.server.post("demo/advance", seconds=2)
        self.server.read(f"files/export?id={transfer}")
        self.server.post(result, transfer=transfer)

    def file(self, kind: str) -> dict[str, Any]:
        [found] = [f for f in self.screen.state["files"] if f["kind"] == kind]
        return found

    def content(self, kind: str) -> bytes:
        """模擬Podにある、いまの中身。"""
        return self.server.read(f"files/content?id={self.file(kind)['id']}")

    def holds(self) -> list[str]:
        return [hold["code"] for hold in self.screen.state["idle"]["current_holds"]]


class PlaceTest(SavingTest):
    """保存先を選べる場合。"""

    def setUp(self) -> None:
        super().setUp()
        self.screen.choose_places()

    def saved_file(self) -> tuple[str, bytes]:
        [saved] = self.screen.saved_files.items()
        return saved


class SavedNormally(PlaceTest):
    def test_only_after_the_file_is_closed(self) -> None:
        """保存02：保存先のファイルを閉じ終えるまで保存済みにせず、閉じ終えてから「手元に保存済み」にする"""
        screen = self.screen
        screen.ready("chat")
        self.talk("最初の質問")
        screen.open("ai/chat")
        screen.save_until_closing()
        time.sleep(1.5)  # この間に、画面は状態を何度か取り直す
        self.assertEqual(self.saved_file()[1], b"")
        self.assertEqual(self.file("conversation")["evacuation"], "unsaved")
        self.assertNotIn("手元に保存済み", screen.text(".chat-history"))
        self.assertEqual(screen.sent("files/saved"), [])

        screen.finish_writing()
        screen.see("手元に保存済み", ".chat-history")
        self.assertEqual(
            self.saved_file(), (self.file("conversation")["name"], self.content("conversation"))
        )
        self.assertEqual(screen.state["unsaved"], [])
        self.assertEqual(self.holds(), [])

    def test_place_is_asked_once_per_save(self) -> None:
        """保存02：保存先は、ファイルの名前と種類を入れて1度だけ尋ねる。選んでいる間は、ほかの保存を始めない"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        self.picture()
        screen.open("files")
        page.evaluate(HOLD_PICKER)
        screen.act("save-file", times=2)
        page.wait("asked === 1")
        screen.act("save-unsaved")
        time.sleep(0.5)
        self.assertEqual(page.evaluate("asked"), 1)
        self.assertEqual(screen.sent("files/export"), [])
        page.evaluate("choose()")
        screen.see("手元に保存済み", ".files")
        [saved] = [f for f in screen.state["files"] if f["evacuation"] == "saved"]
        name = saved["name"]
        self.assertEqual(
            page.evaluate("chosen"),
            [
                {
                    "id": "results",
                    "startIn": "downloads",
                    "suggestedName": name,
                    "types": [{"description": "成果物", "accept": {"image/png": [".png"]}}],
                }
            ],
        )
        self.assertEqual(self.saved_file(), (name, self.server.read(f"files/content?id={saved['id']}")))
        self.assertEqual(
            screen.sent("files/export"), [export_request(screen.state, saved["id"])]
        )


class SavedDuringUpdate(PlaceTest):
    def test_history_grows_while_saving(self) -> None:
        """保存05：書き込んでいる間に会話が増えたら「未保存」に残し、手元にあるのが更新前だと知らせる"""
        screen = self.screen
        screen.ready("chat")
        self.talk("最初の質問")
        before = self.content("conversation")
        screen.open("ai/chat")
        screen.save_until_closing()
        self.talk("次の質問")
        screen.finish_writing()
        screen.see("保存している間に更新されました", ".toasts")
        screen.see("未保存", ".chat-history")
        self.assertNotIn("手元に保存済み", screen.text(".chat-history"))
        self.assertEqual(self.saved_file()[1], before)
        self.assertNotEqual(self.content("conversation"), before)
        self.assertEqual(self.holds(), ["unsaved"])

    def test_save_the_latest_again(self) -> None:
        """保存07：最新の会話履歴を同じ場所へ保存し直すと、中身が入れ替わり、「手元に保存済み」になる"""
        screen = self.screen
        screen.ready("chat")
        self.talk("最初の質問")
        screen.open("ai/chat")
        screen.act("save-file")
        screen.see("手元に保存済み", ".chat-history")
        older = self.saved_file()
        self.talk("次の質問")
        screen.see("未保存", ".chat-history")
        screen.act("save-file")
        screen.see("手元に保存済み", ".chat-history")
        name, data = self.saved_file()
        self.assertEqual((name, data), (older[0], self.content("conversation")))
        self.assertGreater(len(data), len(older[1]))
        self.assertEqual(self.holds(), [])

    def test_part_of_a_zip_is_updated(self) -> None:
        """保存06：ZIPでまとめて書き込んでいる間に会話が増えたら、会話履歴だけを「未保存」に残す"""
        screen = self.screen
        screen.ready("image")
        self.picture()
        self.server.post("ai/start", service="chat", confirm_stop="image")
        self.server.post("demo/advance", seconds=12)
        self.talk("最初の質問")
        before = self.content("conversation")
        screen.open("files")
        self.assertEqual(screen.texts(".files .badge")[:2], ["未保存", "未保存"])
        screen.save_until_closing("save-unsaved")
        self.talk("次の質問")
        screen.finish_writing()
        screen.see("手元に保存済み", ".files")
        self.assertEqual(self.file("output")["evacuation"], "saved")
        self.assertEqual(self.file("conversation")["evacuation"], "unsaved")
        self.assertIn("未保存をすべて保存（1件）", screen.text(".toolbar"))
        place, data = self.saved_file()
        # 入っている中でいまも変わっていないものと、更新前のものとを、分けて知らせる
        screen.see(f"手元の「{place}」に保存しました。", ".toasts")
        screen.see(
            "会話履歴は、保存している間に更新されました。"
            f"手元の「{place}」に入っているのは更新前の内容です。",
            ".toasts",
        )
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            kept = {name: archive.read(name) for name in archive.namelist()}
        self.assertEqual(
            kept,
            {
                self.file("output")["name"]: self.content("output"),
                self.file("conversation")["name"]: before,
            },
        )


class SavedUnderAnotherName(PlaceTest):
    """保存先を選ぶ画面で、候補の名前を変えて保存した場合。"""

    NAME = "履歴確認.md"

    def setUp(self) -> None:
        super().setUp()
        self.screen.ready("chat")
        self.talk("最初の質問")
        self.screen.open("ai/chat")
        self.screen.save_as(self.NAME)

    def test_notice_shows_the_chosen_name(self) -> None:
        """保存14：名前を変えて保存したら、その名前を案内する。付けた名前はサーバーへ送らず、ログには元の名前を残す"""
        screen = self.screen
        screen.act("save-file")
        screen.see(f"手元の「{self.NAME}」に保存しました。", ".toasts")
        screen.see("手元に保存済み", ".chat-history")
        original = self.file("conversation")["name"]
        self.assertNotEqual(original, self.NAME)
        self.assertEqual(self.saved_file(), (self.NAME, self.content("conversation")))
        self.assertNotIn(original, screen.text(".toasts"))
        sent = [f"{unquote(r['url'])} {r.get('postData', '')}" for r in screen.requests]
        self.assertTrue(any("files/saved" in text for text in sent))
        self.assertEqual([text for text in sent if "履歴確認" in text], [])
        [entry] = [e for e in screen.logs if e["operation"] == "手元に保存"]
        self.assertIn(f"{original} を手元に保存しました。", entry["message"])
        self.assertIn("名前を変えて保存した場合も、ここには元の名前を記録します", entry["message"])
        # 同じファイルに上書きしたときも、同じ名前を案内する
        screen.click(".toasts button")
        screen.gone(".toasts .toast")
        self.talk("次の質問")
        screen.see("未保存", ".chat-history")
        screen.act("save-file")
        screen.see(f"手元の「{self.NAME}」に保存しました。", ".toasts")
        self.assertEqual(self.saved_file(), (self.NAME, self.content("conversation")))

    def test_older_copy_is_pointed_out_by_name(self) -> None:
        """保存14：書いている間に会話が増えたら、どのファイルが更新前の内容なのかを、付けた名前で知らせる"""
        screen = self.screen
        before = self.content("conversation")
        screen.save_until_closing()
        self.talk("次の質問")
        screen.finish_writing()
        screen.see(
            f"手元の「{self.NAME}」に入っているのは更新前の内容です。いまの内容は未保存なので", ".toasts"
        )
        self.assertNotIn("に保存しました", screen.text(".toasts"))
        self.assertEqual(self.saved_file(), (self.NAME, before))
        self.assertEqual(self.holds(), ["unsaved"])


class NotWritten(PlaceTest):
    def test_write_failures(self) -> None:
        """保存04：書き込めなければ理由を出し、未保存のまま残す。空のファイルも残さない。やり直すと保存できる"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        stream, handle = "FileSystemWritableFileStream", "FileSystemFileHandle"
        for script, reason, left in (
            (_FAIL % (stream, "write", "QuotaExceededError"), "保存先の空き容量が足りません。", 0),
            (_FAIL % (stream, "close", "NoModificationAllowedError"), "保存先に書き込めませんでした。", 0),
            (_CUT_SHORT, "保存先に、最後まで書き込めませんでした。", 1),
        ):
            with self.subTest(reason=reason):
                page.evaluate(script)
                screen.act("save-file")
                screen.see(reason, ".toasts")
                screen.see("ファイルは未保存のままです。", ".toasts")
                screen.see("未保存", ".results")
                self.assertEqual(len(screen.saved_files), left)
                self.assertEqual(screen.sent("files/saved"), [])
                self.assertEqual(screen.state["transfers"], [])
                self.assertEqual(self.holds(), ["unsaved"])
                self.assertEqual(screen.logs[0]["result"], "failed")
                screen.reload()
        self.assertEqual(page.evaluate(f"typeof {handle}.prototype.remove"), "function")
        screen.act("save-file")
        screen.see("手元に保存済み", ".results")
        self.assertEqual(self.saved_file()[1], self.content("output"))

    def test_failure_while_saving_over_a_copy(self) -> None:
        """保存04：保存済みのものを同じ場所へ保存し直して失敗したら、前の控えも消えているので「未保存」に戻す"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        screen.act("save-file")
        screen.see("手元に保存済み", ".results")
        page.evaluate(_FAIL % ("FileSystemWritableFileStream", "write", "QuotaExceededError"))
        screen.button("もう一度保存")
        screen.see("保存先の空き容量が足りません。「未保存」に戻しました。", ".toasts")
        screen.see("前に保存したファイルは残っていません", ".toasts")
        self.assertEqual(screen.texts(".results .badge"), ["未保存"])
        self.assertEqual(screen.saved_files, {})

    def test_refused_after_choosing_the_old_place(self) -> None:
        """保存04：前と同じ場所を選んだ後で転送を始められなければ、控えはもう空なので、つながり次第「未保存」に戻す"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        screen.act("save-file")
        screen.see("手元に保存済み", ".results")
        page.evaluate(HOLD_PICKER)
        screen.button("もう一度保存")
        page.wait("asked === 1")
        self.server.post("demo/disconnect")
        page.evaluate("choose()")
        screen.see("監視が切れて状態を確認できない", ".toasts")
        screen.see("前に保存したファイルは残っていません", ".toasts")
        self.assertEqual(screen.saved_files, {})
        self.server.post("monitor/reconnect")
        screen.see("未保存", ".results .badge")
        self.assertEqual(self.holds(), ["unsaved"])
        screen.expect_refusals(1)

    def test_cut_off_while_receiving(self) -> None:
        """保存10：受け取れなかったり、途中で切れたりしたら、書き込まずに未保存のまま残す"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        for arrives in (False, True):
            with self.subTest(arrives=arrives):
                screen.open("ai/image")
                page.evaluate(_CUT_OFF % json.dumps(["api/files/export?", arrives]))
                screen.act("save-file")
                screen.see("ファイルは未保存のままです。", ".toasts")
                self.assertEqual(screen.texts(".results .badge"), ["未保存"])
                self.assertEqual(screen.saved_files, {})
                self.assertEqual(screen.sent("files/saved"), [])
                self.assertEqual(self.holds(), ["unsaved"])
                screen.reload()

    def test_cut_off_while_reporting(self) -> None:
        """保存10：書き終えた知らせが届かなければ、書いたファイルは残し、「保存未確認」として守る"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        page.evaluate(_CUT_OFF % json.dumps(["api/files/saved", False]))
        screen.act("save-file")
        screen.see("書き込みは終わりましたが、管理画面に記録できませんでした", ".toasts")
        self.assertEqual(self.saved_file()[1], self.content("output"))
        self.assertEqual(self.holds(), ["transfer", "unsaved"])
        self.server.post("demo/advance", seconds=40)
        screen.see("保存未確認", ".results")
        self.assertEqual(self.holds(), ["unconfirmed"])

    def test_demo_reset_while_saving(self) -> None:
        """保存10：保存の途中でデモを初期化したら、中断したことを知らせ、空のファイルを残さない"""
        screen = self.screen
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        self.server.post("demo/hold", target="transfers", held=True)
        screen.act("save-file")
        screen.see("転送中", ".results")
        self.server.post("demo/reset")
        screen.see("保存を中断しました", ".toasts")
        self.assertEqual(screen.saved_files, {})
        self.assertEqual(screen.sent("files/saved"), [])


class TabClosed(PlaceTest):
    def test_closed_before_the_file_was_written(self) -> None:
        """保存10：書き終える前にタブを閉じたら保存済みにせず、開き直した画面で「保存未確認」と示して守る"""
        first = self.screen
        first.ready("image")
        self.picture()
        first.open("ai/image")
        first.save_until_closing()
        self.assertEqual(first.problems, [])
        first.page.close()

        self.screen = screen = Screen(self.chrome.new_page(), self.server)
        self.server.post("demo/advance", seconds=40)
        screen.open("files")
        self.assertEqual(screen.texts(".files .badge")[:1], ["保存未確認"])
        # 閉じ終えていないので、保存先にあるのは空のファイルだけ
        self.assertEqual(self.saved_file()[1], b"")
        self.assertEqual(self.holds(), ["unconfirmed"])
        [entry] = [e for e in screen.logs if e["operation"] == "手元に保存"]
        self.assertIn("画面を閉じた場合", entry["message"])


class Cancelled(SavingTest):
    """保存先を選ぶ画面も本物を使う。画面を出さないChromeでは、選ばずに閉じたのと同じ結果になる。"""

    def test_nothing_changes(self) -> None:
        """保存03：保存先を選ばずに閉じたら、転送を始めず、持ち出し状況もそのまま残す"""
        screen = self.screen
        screen.ready("image")
        self.picture()
        screen.open("files")
        picture = self.file("output")["id"]
        give_up = evacuation_request(screen.state, picture, needed=False)
        for state, prepare in (
            ("unsaved", lambda: None),
            ("unconfirmed", lambda: self.deliver(picture, "files/unconfirmed")),
            ("saved", lambda: self.deliver(picture, "files/saved")),
            ("not_needed", lambda: self.server.post("files/evacuation", **give_up)),
        ):
            with self.subTest(state=state):
                prepare()
                self.assertEqual(self.file("output")["evacuation"], state)
                screen.caught_up(screen.state)
                screen.act("save-file")
                screen.see("保存を取り消しました。", ".toasts")
                self.assertEqual(self.file("output")["evacuation"], state)
                screen.click(".toasts button")
                screen.gone(".toasts .toast")
        self.assertEqual(screen.sent("files/export"), [])

    def test_types_for_each_format(self) -> None:
        """保存14：種類欄には、その形式だけを渡す。本物の選ぶ画面が、5つの形式と、知らない形式の指定を受け付ける"""
        page = self.screen.page
        self.assertEqual(len(MIME), 5)
        for extension, mime in MIME.items():
            with self.subTest(extension=extension):
                name = json.dumps(f"成果物{extension}")
                types = page.evaluate(f"import('/js/saving.js').then((m) => m.typesFor({name}))")
                accept = {mime.split(";")[0]: [extension]}
                self.assertEqual(types, [{"description": "成果物", "accept": accept}])
        self.assertNotIn("application/octet-stream", MIME.values())
        for extension in (*MIME, ".xyz"):
            with self.subTest(extension=extension):
                # 指定に誤りがあれば、取り消しではなく「選べない」扱い（handle が null）になる
                name = json.dumps(f"成果物{extension}")
                chosen = f"import('/js/saving.js').then((m) => m.choosePlace({name}))"
                self.assertEqual(page.evaluate(chosen, gesture=True), {"cancelled": True})

    def test_cancelled_in_the_stop_dialog(self) -> None:
        """保存03：停止の確認画面で保存を取り消しても、確認画面は残り、確認するまで停止できない"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open()
        screen.act("stop-pod")
        screen.act("save-all")
        time.sleep(1)
        self.assertIn("1件あります", screen.text("dialog"))
        self.assertTrue(page.evaluate("document.querySelector('[data-act=\"confirm-stop\"]').disabled"))
        self.assertEqual(screen.sent("files/export"), [])
        self.assertEqual(screen.state["pod"]["state"], "running")


class WithoutPicker(SavingTest):
    """保存先を選ぶ機能を使えないブラウザー。ダウンロードに渡すしかない。"""

    def setUp(self) -> None:
        super().setUp()
        self.downloads = self.folder / self._testMethodName
        self.downloads.mkdir()
        self.screen.page.downloads_to(self.downloads)

    def downloaded(self) -> Path:
        for _ in range(100):
            done = [p for p in self.downloads.iterdir() if p.suffix != ".crdownload"]
            if done and done[0].stat().st_size:
                return done[0]
            time.sleep(0.05)
        raise AssertionError(f"保存されません：{list(self.downloads.iterdir())}")

    def save_by_download(self) -> None:
        self.screen.page.evaluate(NO_PICKER["機能がない"])
        self.screen.act("save-file")
        self.screen.see("保存未確認")

    def test_unconfirmed_is_shown_and_protected(self) -> None:
        """保存10：ダウンロードに渡しただけのものは「保存未確認」と示し、保存先で確かめるよう案内する"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        for reason, script in NO_PICKER.items():
            with self.subTest(reason=reason):
                screen.open("files")
                page.evaluate(script)
                screen.act("save-file")
                screen.see("この画面では確認できません", ".toasts")
                self.assertEqual(self.downloaded().read_bytes(), self.content("output"))
                self.assertEqual(screen.texts(".files .badge")[:1], ["保存未確認"])
                self.assertIn("「保存未確認」は、", screen.text(".note-warn"))
                self.assertEqual(self.holds(), ["unconfirmed"])
                self.assertEqual(screen.sent("files/saved"), [])
                self.downloaded().unlink()
                screen.reload()
        self.assertEqual(page.evaluate("document.querySelector('.nav-count-files').title"), "未保存・保存未確認 1件")
        screen.go("ホーム")
        self.assertIn("うち1件は「保存未確認」です。", screen.text())

    def test_stop_needs_the_confirmation(self) -> None:
        """保存08：保存未確認のものも停止の確認画面に並べ、消えてもよいと確かめるまで停止しない"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("ai/image")
        self.save_by_download()
        screen.go("ホーム")
        screen.act("stop-pod")
        dialog = screen.text("dialog")
        self.assertIn(self.file("output")["name"], dialog)
        self.assertEqual(screen.texts("dialog .badge"), ["保存未確認"])
        self.assertIn("手元に残っているとは限りません", dialog)
        stop = "document.querySelector('[data-act=\"confirm-stop\"]').disabled"
        self.assertTrue(page.evaluate(stop))
        screen.click('dialog input[type="checkbox"]')
        page.wait(f"!{stop}")
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")
        self.assertIn("保存未確認 1件", screen.logs[0]["message"])

    def test_idle_stop_is_held(self) -> None:
        """保存09：保存未確認のものがある間は自動停止を保留し、理由を示す。書き終えたと確かめると外れる"""
        screen = self.screen
        screen.ready("image")
        self.server.post(
            "settings", rate="0.60", idle_enabled=True, idle_minutes=15, notice_minutes=2, extend_minutes=30
        )
        self.server.post("demo/clock", auto=False)
        self.picture()
        screen.open("ai/image")
        self.save_by_download()
        screen.go("ホーム")  # 画面を移るのも操作に数えるので、時計を進める前に済ませる
        self.server.post("demo/advance", seconds=17 * 60 + 30)
        screen.see("期限を過ぎましたが、停止していません。")
        self.assertIn("保存未確認の成果物が1件あります", screen.text(".hold-list"))
        self.assertIn("稼働中", screen.text(".status-pod"))
        screen.choose_places()
        screen.open("ai/image")
        screen.button("もう一度保存")
        screen.see("手元に保存済み", ".results")
        self.assertEqual(screen.state["idle"]["phase"], "counting")
        self.server.post("demo/advance", seconds=17 * 60 + 30)
        screen.see("停止済み", ".status-pod")

    def test_not_needed_after_checking(self) -> None:
        """保存11：保存先で確かめたら「保存不要にする」で保護を外せる。「未保存に戻す」と、また守る"""
        screen, page = self.screen, self.screen.page
        screen.ready("image")
        self.picture()
        screen.open("files")
        self.save_by_download()
        screen.button("保存不要にする")
        screen.see("保存不要", ".files .badge")
        self.assertEqual(self.holds(), [])
        self.assertFalse(screen.exists(".note-warn"))
        screen.go("ホーム")
        screen.act("stop-pod")
        self.assertIn("未保存の成果物 ありません。", screen.text("dialog"))
        self.assertFalse(page.evaluate("document.querySelector('[data-act=\"confirm-stop\"]').disabled"))
        screen.button("戻る")
        screen.go("ファイル")
        screen.button("未保存に戻す")
        screen.see("未保存", ".files .badge")
        self.assertEqual(self.holds(), ["unsaved"])


class StopAfterUpdate(PlaceTest):
    def test_old_confirmation_is_dropped(self) -> None:
        """保存08：確認にチェックを入れた後で会話が増えたら、チェックを外して理由を示し、確認し直すまで停止しない"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.talk("最初の質問")
        seen = stop_request(screen.state)
        screen.open()
        screen.act("stop-pod")
        check, stop = 'dialog input[type="checkbox"]', '[data-act="confirm-stop"]'
        screen.click(check)
        page.wait(f"!document.querySelector('{stop}').disabled")

        self.talk("次の質問")
        [history] = screen.state["unsaved"]
        self.assertEqual(seen["acknowledged"], [{"id": history, "version": 1}])
        screen.see("確認した後に、未保存の成果物が変わりました。", "dialog")
        self.assertFalse(page.evaluate(f"document.querySelector('{check}').checked"))
        self.assertTrue(page.evaluate(f"document.querySelector('{stop}').disabled"))
        # 画面の更新が間に合わず、古い確認が届いた場合も、サーバーが断る
        with self.assertRaisesRegex(AssertionError, "UNSAVED_CHANGED"):
            self.server.post("pod/stop", **seen)
        self.assertEqual(screen.state["pod"]["state"], "running")

        time.sleep(1.1)  # 変わってすぐに入れたチェックは、変わる前の一覧への確認とみなされる
        screen.click(check)
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")
        self.assertEqual(
            screen.sent("pod/stop"), [{**seen, "acknowledged": [{"id": history, "version": 2}]}]
        )

    def test_save_in_the_dialog_then_stop(self) -> None:
        """保存08：停止の確認画面から保存すると、書き終えてから一覧が空になり、そのまま停止できる"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.talk("最初の質問")
        data = self.content("conversation")
        screen.open()
        screen.act("stop-pod")
        screen.save_until_closing("save-all")
        self.assertIn("ファイルの転送中です", screen.text("dialog"))
        self.assertTrue(page.evaluate("document.querySelector('[data-act=\"confirm-stop\"]').disabled"))
        screen.finish_writing()
        screen.see("未保存の成果物 ありません。", "dialog")
        self.assertEqual(self.saved_file()[1], data)
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")


if __name__ == "__main__":
    unittest.main()
