"""第2回レビューの修正：添付の上限の案内と、プレビューの後始末を、実際のChromeで確かめる。"""

import json
import unittest
import wave
from pathlib import Path

from runpod_manager.core.forms import FORMS
from tests.e2e.cdp import PageError
from tests.e2e.test_acceptance import FileTest
from tests.e2e.test_details import DetailTest
from tests.e2e.test_layout import StateTest
from tests.support import acknowledged

NOTICE = ".left-out"

# プレビュー用に作ったURLと、解放したURLを記録する。動きは変えない
_RECORD = """
(() => {
  const { createObjectURL, revokeObjectURL } = URL;
  window.previews = { made: [], released: [] };
  URL.createObjectURL = (file) => {
    const url = createObjectURL.call(URL, file);
    previews.made.push({ name: file.name, url });
    return url;
  };
  URL.revokeObjectURL = (url) => {
    previews.released.push(url);
    revokeObjectURL.call(URL, url);
  };
})()
"""

_ALIVE = "previews.made.filter(({ url }) => !previews.released.includes(url)).map(({ name }) => name).sort()"
_DRAW = "import('/js/store.js').then(({ update }) => { update(); return new Promise((done) => setTimeout(done)); })"

# 決めた操作の応答を、go() を呼ぶまで届かなくする。送る内容は変えない
_HOLD = """
(() => {
  const real = window.fetch;
  window.waiting = false;
  const gate = new Promise((resolve) => { window.go = resolve; });
  window.fetch = async (url, options) => {
    if (String(url) === %s) {
      window.waiting = true;
      await gate;
    }
    return real(url, options);
  };
})()
"""

# 次の送信の返事だけを、監視が切れて、送る前の会話しか分からない内容にする
_LOST_REPLY = """
(() => {
  const real = window.fetch;
  window.fetch = async (url, options) => {
    const response = await real(url, options);
    if (String(url) !== 'api/jobs/submit') return response;
    window.fetch = real;
    window.lost = true;
    const body = await response.json();
    Object.assign(body.state, { known: false, workspace: { messages: [] } });
    return Response.json(body);
  };
})()
"""


class PreviewTest(DetailTest):
    def setUp(self) -> None:
        super().setUp()
        self.screen.page.evaluate(_RECORD)

    def picture(self, name: str) -> Path:
        return self.make_file(name, "images/landscape_1.png")

    def voice(self, name: str) -> Path:
        return self.make_file(name, "audio/voice_low.wav")

    def remove(self, name: str) -> None:
        self.screen.click(f'[aria-label="{name} の選択をやめる"]')

    def assert_alive(self, *names: str) -> None:
        """まだ解放していないプレビューが、ちょうどこれだけになっている。"""
        page, expected = self.screen.page, sorted(names)
        try:
            page.wait(f"JSON.stringify({_ALIVE}) === JSON.stringify({json.dumps(expected)})", timeout=3)
        except PageError:
            self.assertEqual(page.evaluate(_ALIVE), expected)
        # 解放は描画のあとに行う。もう一度描いても、残すべきものは残っている
        page.evaluate(_DRAW)
        self.assertEqual(page.evaluate(_ALIVE), expected)
        made, released = page.evaluate("[previews.made.map(({ url }) => url), previews.released]")
        self.assertEqual(len(released), len(set(released)), "同じものを2度解放しています")
        self.assertLessEqual(set(released), set(made))

    def assert_loaded(self, within: str, count: int) -> None:
        """プレビューの画像が、どれも実際に読み込めて見えている。"""
        self.screen.page.wait(
            f"((all) => all.length === {count} && all.every((el) => el.complete && el.naturalWidth > 0))"
            f"([...document.querySelectorAll('{within} img')])",
            timeout=5,
            message=f"{within} に、{count}枚の画像が見える",
        )

    def hold(self, path: str) -> None:
        self.screen.page.evaluate(_HOLD % json.dumps(path))


# --- レビュー1：上限を超えて選んだとき -----------------------------------------


class AttachLimit(PreviewTest):
    def setUp(self) -> None:
        super().setUp()
        self.files = {letter: self.picture(f"比較{letter}.png") for letter in "ABCDEFGHI"}
        self.screen.ready("chat")
        self.show(FORMS["chat"])

    def pick(self, letters: str) -> None:
        self.screen.page.set_files("#chat-images", [self.files[letter] for letter in letters])

    def names(self, letters: str) -> list[str]:
        return [self.files[letter].name for letter in letters]

    def assert_attached(self, letters: str) -> None:
        """プレビュー、「今回の設定」、送る内容が、同じ画像を同じ順に並べている。"""
        page, names = self.screen.page, self.names(letters)
        page.wait(f"document.querySelectorAll('.attachments .attachment').length === {len(names)}")
        self.assertEqual(self.screen.texts(".attachments .file-name"), names)
        self.assert_loaded(".attachments", len(names))
        listed = self.settings_shown(".composer")["添付画像"]
        self.assertEqual(listed, f"{len(names)}枚（{'、'.join(names)}）")
        params = page.evaluate(
            "import('/js/forms.js').then((forms) => forms.paramsOf(forms.readForm('chat')))"
        )
        self.assertEqual([image["name"] for image in params["images"]], names)
        self.assert_alive(*names)

    def assert_sent(self, letters: str) -> None:
        """実際に送ると、見えていた画像だけが届き、案内は消える。"""
        screen, names = self.screen, self.names(letters)
        screen.fill("#chat-message", "いちばん明るい写真はどれですか。")
        screen.act("submit-chat")
        screen.see("いちばん明るい写真はどれですか。", ".messages")
        screen.gone(".attachments")
        self.assertFalse(screen.exists(NOTICE))
        self.assertEqual([image["name"] for image in self.last_params["images"]], names)
        self.assertEqual(screen.texts(".message-user .message-files .file-name"), names)
        self.assert_loaded(".message-user .message-files", len(names))
        # 名前を出すのは画面だけ。ログには、加えた画像も外れた画像も書かない
        self.assertNotIn("比較", json.dumps(screen.logs, ensure_ascii=False))

    def test_five_at_once(self) -> None:
        """レビュー1：空の状態から5枚を選ぶと、先頭の4枚だけを加え、外れた画像の名前を示して、4枚を送る"""
        self.pick("ABCDE")
        self.screen.see("画像は4枚までです。今回選んだ5枚のうち、先頭の4枚を追加しました。", NOTICE)
        self.assertIn("添付していない画像：「比較E.png」", self.screen.text(NOTICE))
        self.assert_attached("ABCD")
        # 外れた画像には、プレビューも作らない
        self.assertEqual(self.screen.page.evaluate("previews.made.length"), 4)
        self.assert_sent("ABCD")

    def test_two_more_after_three(self) -> None:
        """レビュー1：3枚ある状態で2枚を選ぶと、先頭の1枚だけを加え、外れた画像の名前を示して、4枚を送る"""
        self.pick("ABC")
        self.assert_attached("ABC")
        self.assertFalse(self.screen.exists(NOTICE), "上限までなら、案内は要らない")
        self.pick("DE")
        self.screen.see("画像は4枚までです。今回選んだ2枚のうち、先頭の1枚を追加しました。", NOTICE)
        self.assertIn("添付していない画像：「比較E.png」", self.screen.text(NOTICE))
        self.assert_attached("ABCD")
        self.assertEqual(self.screen.page.evaluate("previews.made.length"), 4)
        self.assert_sent("ABCD")

    def test_one_out_one_in(self) -> None:
        """レビュー1：1枚外すと案内が消えてまた選べるようになり、外れていた画像を加えて、4枚を送る"""
        self.pick("ABC")
        self.pick("DE")
        self.screen.see("先頭の1枚を追加しました。", NOTICE)
        self.assertTrue(self.screen.page.evaluate("document.querySelector('#chat-images').disabled"))
        self.remove("比較B.png")
        self.screen.gone(NOTICE)
        self.assert_attached("ACD")
        self.pick("E")
        self.assert_attached("ACDE")
        self.assertFalse(self.screen.exists(NOTICE))
        self.assertEqual(self.screen.page.evaluate("previews.made.length"), 5)
        self.assert_sent("ACDE")

    def test_notice_stays_until_it_is_settled(self) -> None:
        """レビュー1：案内は、文章を書いても、表示や配色や画面を変えても残り、選び直すと新しい内容になる"""
        screen = self.screen
        self.pick("ABCDEFGHI")
        # 名前は3つまで。残りは枚数で示す
        screen.see("今回選んだ9枚のうち、先頭の4枚を追加しました。", NOTICE)
        self.assertIn(
            "添付していない画像：「比較E.png」「比較F.png」「比較G.png」ほか2枚", screen.text(NOTICE)
        )
        before = screen.text(NOTICE)
        screen.type("#chat-message", "見比べてください")
        for view in ("detail", "simple"):
            screen.view("chat", view)
            self.assertEqual(screen.text(NOTICE), before)
        screen.theme("dark")
        screen.go("ホーム")
        screen.open("ai/chat")
        self.assertEqual(screen.text(NOTICE), before)
        # 読み上げソフトには、現れたときに伝わる
        self.assertEqual(screen.page.spoken(NOTICE)[0]["role"], "alert")
        self.remove("比較A.png")
        self.pick("HI")
        screen.see("今回選んだ2枚のうち、先頭の1枚を追加しました。", NOTICE)
        self.assertIn("添付していない画像：「比較I.png」", screen.text(NOTICE))
        self.assertNotIn("比較E.png", screen.text(NOTICE))
        self.assert_attached("BCDH")


class AttachNoticeLook(FileTest, StateTest):
    LONG = "とても長い名前の写真ファイル（2026年12月に撮影した湖と山並みの風景・修正前）"
    SOLID = "IMG_20261225_very_long_file_name_without_any_space_to_break_the_line"

    def test_notice_is_seen_and_readable(self) -> None:
        """レビュー1：幅390〜1,920pxの明暗で、案内は選んだ直後に見える場所へ出て、長い名前でも欠けない"""
        screen, page = self.screen, self.screen.page
        files = [
            self.make_file(f"{name}_{number}.png", "images/landscape_1.png")
            for number, name in enumerate((self.LONG, self.SOLID) * 4)
        ]
        for width, height, mobile in (
            (390, 844, True), (768, 1024, False), (1024, 768, False), (1366, 768, False), (1920, 1080, False),
        ):  # fmt: skip
            page.viewport(width, height, mobile=mobile)
            for theme, view in (("light", "simple"), ("dark", "detail")):
                with self.subTest(width=width, theme=theme, view=view):
                    self.server.post("appearance", theme=theme)
                    self.show("chat_ready", "ai/chat", None)
                    screen.view("chat", view)
                    # 「画像を添付」を押したときの場所から、画面を動かさずに確かめる
                    page.evaluate(
                        "document.querySelector('#chat-images').closest('label').scrollIntoView({ block: 'center' })"
                    )
                    page.set_files("#chat-images", files)
                    screen.see("先頭の4枚を追加しました。", NOTICE)
                    page.wait(_SEEN % json.dumps(NOTICE), timeout=3, message="案内が、画面の中に隠れずに見える")
                    for check in ("layout", "contrast", "controls"):
                        self.assertEqual(self.audit(check), [], check)


# 案内の左上、右下、中央が、どれも画面の中にあり、ほかの部品に覆われていない
_SEEN = """
((notice) => {
  const { left, right, top, bottom } = notice.getBoundingClientRect();
  const spots = [[left + 9, top + 9], [right - 9, bottom - 9], [(left + right) / 2, (top + bottom) / 2]];
  return spots.every(([x, y]) => notice.contains(document.elementFromPoint(x, y)));
})(document.querySelector(%s))
"""


# --- レビュー2：使い終えたプレビュー -------------------------------------------


class PreviewCleanup(PreviewTest):
    def test_removed_or_replaced(self) -> None:
        """レビュー2：選択をやめるか選び直すと、その画像や音声のプレビューだけを、どの用途でもすぐに解放する"""
        screen, page = self.screen, self.screen.page
        self.show(FORMS["chat"])
        page.set_files("#chat-images", [self.picture("外す画像.png"), self.picture("残す画像.png")])
        self.assert_alive("外す画像.png", "残す画像.png")
        self.remove("外す画像.png")
        self.assert_alive("残す画像.png")
        self.assert_loaded(".attachments", 1)

        for form_id, box, make, kind in (
            ("image_edit", "#image-source", self.picture, "png"),
            ("tts", "#tts-voice_file", self.voice, "wav"),
            ("score", "#score-source", self.voice, "wav"),
        ):
            with self.subTest(form=form_id):
                self.show(FORMS[form_id])
                if form_id == "tts":
                    screen.view("tts", "detail")
                    screen.choose("tts-voice_source", "reference")
                first, second = make(f"{form_id}の前.{kind}"), make(f"{form_id}の後.{kind}")
                page.set_files(box, [first])
                self.assert_alive("残す画像.png", first.name)
                page.set_files(box, [second])
                self.assert_alive("残す画像.png", second.name)
                screen.see(second.name, ".source-file")
                self.remove(second.name)
                self.assert_alive("残す画像.png")

        self.show(FORMS["chat"])
        self.assert_loaded(".attachments", 1)
        self.remove("残す画像.png")
        self.assert_alive()

    def test_drafts_are_kept(self) -> None:
        """レビュー2：簡易と詳細、配色、画面、声質の方式、作り方を変えても、初期値に戻しても、下書きは解放しない"""
        screen, page = self.screen, self.screen.page
        picture, source = self.picture("質問の画像.png"), self.picture("編集する画像.png")
        voice, sound = self.voice("参考の声.wav"), self.voice("練習の録音.wav")
        everything = [file.name for file in (picture, source, voice, sound)]

        self.show(FORMS["chat"])
        page.set_files("#chat-images", [picture])
        self.show(FORMS["image_edit"])
        page.set_files("#image-source", [source])
        self.show(FORMS["score"])
        page.set_files("#score-source", [sound])
        self.show(FORMS["tts"], "detail")
        screen.choose("tts-voice_source", "reference")
        page.set_files("#tts-voice_file", [voice])
        screen.fill("#tts-speed", "1.2")
        self.assert_alive(*everything)

        # いまは使わない方式や作り方にしても、戻せば使えるように残す
        screen.choose("tts-voice_source", "preset")
        self.assert_alive(*everything)
        screen.act("reset-all-tts")
        screen.see("すべて初期値", ".detail-head")
        self.assert_alive(*everything)
        self.show(FORMS["image_new"])
        self.assert_alive(*everything)

        for theme, view in (("dark", "detail"), ("light", "simple"), ("auto", "detail")):
            screen.theme(theme)
            for service in ("chat", "tts", "image", "score"):
                screen.open(f"ai/{service}")
                screen.view(service, view)
            screen.go("ホーム")
            self.assert_alive(*everything)

        # 画面の部品を作り直しても、同じURLから読み込める
        self.show(FORMS["chat"])
        self.assert_loaded(".attachments", 1)
        self.show(FORMS["image_edit"])
        self.assert_loaded(".source-file", 1)
        self.show(FORMS["tts"])
        screen.choose("tts-voice_source", "reference")
        page.wait("document.querySelector('.source-file audio')?.readyState >= 1")
        self.assertIn(voice.name, screen.text(".source-file"))
        self.show(FORMS["score"])
        page.wait("document.querySelector('.source-file audio')?.readyState >= 1")
        self.assertIn(sound.name, screen.text(".source-file"))
        self.assert_alive(*everything)

    def send(self, text: str) -> None:
        self.screen.fill("#chat-message", text)
        self.screen.act("submit-chat")
        self.screen.see(text, ".messages")
        self.screen.finish_jobs()

    def test_conversation_keeps_its_pictures(self) -> None:
        """レビュー2：送った画像は、入力欄が空になっても会話で見られる。会話が消えたら解放し、下書きは残す"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        first, second = self.picture("一枚目.png"), self.picture("二枚目.png")
        page.set_files("#chat-images", [first, second])
        self.send("二枚を比べてください")
        screen.gone(".attachments")
        self.assert_alive(first.name, second.name)

        # 同じ画像を選び直して外しても、会話の画像には影響しない
        page.set_files("#chat-images", [first])
        self.assert_alive(first.name, first.name, second.name)
        self.remove(first.name)
        self.assert_alive(first.name, second.name)
        # 別の画面から戻ると、画像の部品は作り直される。それでも読み込める
        screen.go("ホーム")
        screen.open("ai/chat")
        self.assert_loaded(".message-user .message-files", 2)

        draft = self.picture("書きかけの画像.png")
        page.set_files("#chat-images", [draft])
        self.assert_alive(first.name, second.name, draft.name)
        self.server.post("pod/stop", acknowledged=acknowledged(screen.state))
        screen.caught_up(self.server.post("demo/advance", seconds=30)["state"])
        self.assertEqual(screen.state["workspace"]["messages"], [])
        self.assert_alive(draft.name)
        self.assert_loaded(".attachments", 1)

        # デモの初期化でも同じ
        screen.ready("chat")
        self.send("この画像について教えてください")
        self.assert_alive(draft.name)
        screen.caught_up(self.server.post("demo/reset")["state"])
        self.assert_alive()

    def test_cancelled_message(self) -> None:
        """レビュー2：待っているメッセージを取り消すと、その画像だけを解放し、ほかのメッセージの画像は残す"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.server.post("demo/hold", target="jobs", held=True)
        self.show(FORMS["chat"])
        first, second = self.picture("処理中の画像.png"), self.picture("待ちの画像.png")
        for file, text in ((first, "先に送る質問"), (second, "あとから送る質問")):
            page.set_files("#chat-images", [file])
            screen.fill("#chat-message", text)
            screen.act("submit-chat")
            screen.see(text, ".messages")
            screen.gone(".attachments")
        self.assert_loaded(".message-user .message-files", 2)
        self.assert_alive(first.name, second.name)
        screen.go("ホーム")
        screen.button("待ちを取り消す")
        self.assert_alive(first.name)
        screen.open("ai/chat")
        self.assertNotIn("あとから送る質問", screen.text(".messages"))
        self.assert_loaded(".message-user .message-files", 1)

    def test_replaced_while_playing(self) -> None:
        """レビュー2：大きな音声を、読み込みや再生の途中で選び直しても外しても、エラーを出さずに解放する"""
        page = self.screen.page
        files = []
        for number in range(3):
            files.append(self.folder / f"長い録音{number}.wav")
            with wave.open(str(files[-1]), "wb") as sound:
                sound.setparams((2, 2, 48_000, 0, "NONE", ""))
                sound.writeframes(bytes(4 * 48_000 * 60))  # 1分、11MB
        self.show(FORMS["score"])
        for file in files:  # 読み込みを待たずに、続けて選び直す
            page.set_files("#score-source", [file])
        self.assert_alive(files[-1].name)
        audio = "document.querySelector('.source-file audio')"
        page.wait(f"{audio}.readyState >= 1")
        self.assertAlmostEqual(page.evaluate(f"{audio}.duration"), 60, delta=0.1)

        def play() -> None:
            # 利用者が押したときと同じ扱いで再生する。操作のない再生は、Chromeが断る
            page.call("Runtime.evaluate", expression=f"{audio}.play()", awaitPromise=True, userGesture=True)
            page.wait(f"{audio}.currentTime > 0", timeout=5)

        for file in files[:2]:
            play()
            page.set_files("#score-source", [file])
            self.assert_alive(file.name)
            page.wait(f"{audio}.readyState >= 1")
        play()
        self.remove(files[1].name)
        self.assert_alive()

    def test_removed_while_sending(self) -> None:
        """レビュー2：送信の応答を待つ間に添付を外しても、続けて送信を押しても、送った画像は会話で見られる"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        first, second = self.picture("先に外す画像.png"), self.picture("残す画像.png")
        page.set_files("#chat-images", [first, second])
        screen.type("#chat-message", "二枚を比べてください")
        self.hold("api/jobs/submit")
        for _ in range(2):
            page.press("Enter", ctrl=True)
            page.wait("window.waiting")
        self.remove(first.name)
        page.wait("document.querySelectorAll('.attachment').length === 1")
        self.assert_alive(first.name, second.name)
        page.evaluate("go()")
        screen.see("二枚を比べてください", ".messages")
        self.assertEqual(screen.texts(".message-user .message-files .file-name"), [first.name, second.name])
        self.assert_loaded(".message-user .message-files", 2)
        self.assertEqual(len(screen.sent("jobs/submit")), 1)
        # 外さなかった画像は、入力欄にも残っている。ここで外しても、会話の画像は消えない
        self.remove(second.name)
        screen.gone(".attachments")
        self.assert_alive(first.name, second.name)
        screen.go("ホーム")
        screen.open("ai/chat")
        self.assert_loaded(".message-user .message-files", 2)

    def test_removed_while_sending_fails(self) -> None:
        """レビュー2：応答を待つ間に外した画像は、送信に失敗したら解放し、残りは送り直せるように残す"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        first, second = self.picture("先に外す画像.png"), self.picture("残す画像.png")
        page.set_files("#chat-images", [first, second])
        screen.type("#chat-message", "二枚を比べてください")
        self.hold("api/jobs/submit")
        screen.act("submit-chat")
        page.wait("window.waiting")
        self.remove(first.name)
        self.assert_alive(first.name, second.name)
        # 届く前に会話AIが終わっていて、断られる
        self.server.post("ai/end", service="chat")
        self.server.post("demo/advance", seconds=30)
        page.evaluate("go()")
        screen.see("受け付けられませんでした", ".problems")
        self.assert_alive(second.name)
        self.assert_loaded(".attachments", 1)
        self.assertEqual(self.value("#chat-message"), "二枚を比べてください")
        # わざと起こした拒否の記録だけは、起きて当然なので除く
        page.events[:] = [e for e in page.events if "status of 409" not in json.dumps(e)]

    def test_monitor_lost(self) -> None:
        """レビュー2：監視が切れて会話を確認できない間は、消えたと決めつけず、つながり直せばまた見られる"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        picture = self.picture("送った画像.png")
        page.set_files("#chat-images", [picture])
        # 受け付けた直後に監視が切れ、その返事には、まだ送る前の会話しか入っていない状況を作る
        page.evaluate(_LOST_REPLY)
        screen.type("#chat-message", "この画像について教えてください")
        screen.act("submit-chat")
        screen.see("この画像について教えてください", ".messages")
        self.assertTrue(page.evaluate("window.lost"))
        self.assert_loaded(".message-user .message-files", 1)
        screen.finish_jobs()

        screen.caught_up(self.server.post("demo/disconnect")["state"])
        self.assertFalse(screen.state["known"])
        self.assert_loaded(".message-user .message-files", 1)
        self.assert_alive(picture.name)
        screen.caught_up(self.server.post("monitor/reconnect")["state"])
        self.assertTrue(screen.state["known"])
        self.assert_loaded(".message-user .message-files", 1)
        self.assert_alive(picture.name)

    def test_no_old_picture_for_a_new_message(self) -> None:
        """レビュー2：初期化のあとに番号が同じになった別の依頼へ、前の画像を表示しない"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        page.set_files("#chat-images", [self.picture("前の画像.png")])
        self.send("前の質問")
        self.assert_loaded(".message-user .message-files", 1)
        [before] = {message["job"] for message in screen.state["workspace"]["messages"]}
        # この画面が状態を読みに行く前に、別のタブで初期化と送信が済んだ状況を作る
        self.hold("api/state")
        page.wait("window.waiting")
        self.server.post("demo/reset")
        self.server.post("ai/start", service="chat")
        self.server.post("demo/advance", seconds=12)
        job = self.server.post(
            "jobs/submit",
            service="chat",
            params={"message": "別のタブの質問", "images": [{"name": "別の画像.png", "size": 1}]},
            request_id="another-tab",
        )["data"]["job"]
        self.assertEqual(job, before, "番号が重ならないと、この試験の意味がありません")
        page.evaluate("go()")
        screen.see("別の画像.png", ".message-user")
        self.assertFalse(screen.exists(".message-files img"))
        self.assert_alive()


if __name__ == "__main__":
    unittest.main()
