"""第4回の合格条件のうち、画面で確かめるもの。実モデル用の画面を、実際のChromeで操作する。

返答は、模擬の推論サーバーが作る決まった文。本物のモデルの品質と速さは、ここでは確かめられない。
"""

import json
import unittest
from typing import Any

from runpod_manager.core.limits import IMAGES
from tests.e2e.cdp import Page
from tests.e2e.live_screen import BLUE, GREEN, NOTICE, RED, WHITE, LiveServer, LiveTest
from tests.e2e.screen import ROUTES, AppServer
from tests.e2e.test_acceptance import FileTest

# 質問の返事を、決めた回数だけ届かなくする。サーバーには届いている
_LOSE_REPLIES = """
((times) => {
  const real = window.fetch;
  window.lost = 0;
  window.fetch = async (url, options) => {
    const response = await real(url, options);
    if (url !== 'api/jobs/submit' || window.lost >= times) return response;
    window.lost += 1;
    throw new TypeError('Failed to fetch');
  };
})(%d)
"""


# 会話の一覧で、いちばん下までの残りが、1画素以下か
_AT_BOTTOM = "((box) => box.scrollHeight - box.scrollTop - box.clientHeight <= 1)(document.getElementById('messages'))"
_LONGER_THAN_SEEN = "((box) => box.scrollHeight - box.clientHeight > 100)(document.getElementById('messages'))"


def turn_wheel(page: Page, amount: int) -> None:
    """会話の一覧の上で、マウスのホイールを回す。"""
    x, y = page.evaluate(
        "((list) => { list.scrollIntoView({ block: 'center', behavior: 'instant' });"
        " const box = list.getBoundingClientRect(); return [box.left + box.width / 2, box.top + box.height / 2]; })"
        "(document.getElementById('messages'))"
    )
    page.call("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=amount)


def colors(row: dict[str, Any]) -> list[list[list[int]]]:
    """推論サーバーに届いた画像の、中央の色。質問ごとに、届いた順。"""
    return [[image["center"] for image in m["images"]] for m in row["messages"] if m["role"] == "user"]


class Conversation(LiveTest):
    behavior = {"load_seconds": 1.5, "first_seconds": 0.8, "piece_seconds": 0.05}

    def test_from_start_to_end(self) -> None:
        """第4回T12：ホームから起動し、写真1枚と質問への返答が少しずつ出る。追質問もでき、終えると料金の注意が残る"""
        screen, page = self.screen, self.screen.page
        self.assertEqual(screen.text(".strip strong"), "実モデル用・模擬試験")
        self.assertIn("返答は決まった文で、AIは動いていません", screen.text(".strip"))
        self.assertIn("模擬試験", page.evaluate("document.title"))
        self.assertIn("停止中", screen.text(".now"))
        screen.act("start-chat")
        screen.see("読込中", ".now")
        screen.see("モデルをGPUに読み込んでいます", ".now")
        screen.click(".now a", "会話画面を開く", timeout=20)
        screen.see("まだ会話はありません", ".chat")

        photo = self.picture("旅行の写真　その①.png", RED, (64, 48))
        screen.attach(photo)
        screen.see(photo.name, ".attachments")
        screen.type("#chat-message", "何が写っていますか")
        page.press("Enter", ctrl=True)
        screen.see("返答を待っています", ".reply-bar")
        screen.see("【模擬試験の返答】", ".message-ai")
        early = screen.text(".message-ai .message-text")
        self.assertTrue(screen.exists('[data-act="stop-reply"]'))
        [first] = screen.answers(1)
        self.assertIn("1枚目は 64×48 画素で、中央は赤です。", first)
        self.assertLess(len(early), len(screen.text(".message-ai .message-text")), "返答が一度に出ています")
        self.assertFalse(screen.exists(".reply-bar"))

        second = screen.ask("それを一文で説明して", 2)
        self.assertIn("前に受け取った1枚の画像も見ています", second)
        self.assertIn("「それを一文で説明して」", second)
        rows = self.received()
        self.assertEqual([[m["role"] for m in row["messages"]] for row in rows], [["user"], ["user", "assistant", "user"]])
        self.assertEqual([colors(row) for row in rows], [[[list(RED)]], [[list(RED)], []]])

        screen.act("end-ai")
        self.assertIn("この画面が起動した推論サーバーだけを終了し", screen.text("dialog"))
        self.assertIn(NOTICE, screen.text("dialog"))
        screen.act("confirm-end")
        screen.see("停止中", ".service-head")
        self.assertIn(NOTICE, screen.text(".note-cost"))
        self.assertIn("何が写っていますか", screen.text(".messages"))

    def test_by_touch_on_a_phone(self) -> None:
        """第4回T12：390px幅のダークで、指だけで、起動、詳細設定、送信、中断、送り直し、新しい会話、終了まで行える"""
        screen, page = self.screen, self.screen.page
        page.viewport(390, 844, mobile=True)
        page.color_scheme("dark")
        screen.open("ai/chat")
        screen.tap('[data-act="start-chat"]')
        screen.see("利用可能", ".service-head")
        screen.tap('input[name="chat-view"][value="detail"]')
        screen.tap("#chat-max_tokens")
        page.press("a", ctrl=True)
        page.insert_text("256")
        screen.tap('input[name="chat-view"][value="simple"]')
        screen.attach(self.picture("花.png", GREEN))
        screen.tap("#chat-message")
        page.insert_text("この花の色は？")
        screen.tap('[data-act="submit-chat"]')
        screen.see("【模擬試験", ".message-ai")
        screen.tap('[data-act="stop-reply"]')
        screen.see("中断しました", ".messages")
        screen.tap('[data-act="restore-question"]')
        self.assertEqual(screen.draft(), ("この花の色は？", ["花.png"]))
        screen.tap('[data-act="submit-chat"]')
        self.assertIn("中央は緑です", screen.answers(2)[-1])
        self.assertEqual([row["settings"]["max_tokens"] for row in self.received()], [256, 256])

        screen.tap('[data-act="new-chat"]')
        screen.tap('[data-act="confirm-new-chat"]')
        screen.see("まだ会話はありません", ".chat")
        screen.tap('[data-act="end-ai"]')
        screen.tap('[data-act="confirm-end"]')
        screen.see("停止中", ".service-head")


class Images(LiveTest):
    def test_order_of_look_alikes(self) -> None:
        """第4回T06：同じ名前、同じバイト数の2枚が、選んだ順に届く。逆に選べば逆に届き、追質問もできる"""
        screen = self.screen
        first = self.picture("見本.png", RED, sub="その1")
        second = self.picture("見本.png", BLUE, sub="その2")
        self.assertEqual(first.stat().st_size, second.stat().st_size)
        screen.start()
        screen.attach(first, second)
        answer = screen.ask("左から順に色を教えて", 1)
        self.assertRegex(answer, "1枚目は .*中央は赤です。 2枚目は .*中央は青です。")
        screen.new_chat()
        screen.attach(second, first)
        answer = screen.ask("左から順に色を教えて", 1)
        self.assertRegex(answer, "1枚目は .*中央は青です。 2枚目は .*中央は赤です。")
        self.assertIn("前に受け取った2枚の画像も見ています", screen.ask("1枚目をもう一度", 2))
        red, blue = list(RED), list(BLUE)
        self.assertEqual(
            [colors(row) for row in self.received()],
            [[[red, blue]], [[blue, red]], [[blue, red], []]],
        )

    def test_what_is_left_out(self) -> None:
        """第4回T07：5枚目と、画像ではないファイルは、名前と理由を示して加えない。選んだだけでは転送しない"""
        screen = self.screen
        screen.start()
        self.assertIn("送信すると画像がPodに転送されます", screen.text(".transfer-note"))
        memo = self.folder / "メモ.txt"
        memo.write_text("画像ではない", encoding="utf-8")
        photos = [self.picture(f"{n}枚目.png", color) for n, color in enumerate((RED, BLUE, GREEN, WHITE, RED), 1)]
        # 種類を絞った選択画面でも、利用者は「すべてのファイル」を選べる
        screen.page.evaluate("document.getElementById('chat-images').removeAttribute('accept')")
        screen.attach(memo, *photos)
        screen.see("2件は添付していません", ".left-out")
        notice = screen.text(".left-out")
        self.assertIn("「メモ.txt」：JPEGでもPNGでもありません", notice)
        self.assertIn(f"「5枚目.png」：{IMAGES.count}枚を超えます", notice)
        self.assertEqual(screen.draft()[1], [f"{n}枚目.png" for n in range(1, 5)])
        self.assertEqual(self.uploads(), 0)
        answer = screen.ask("", 1)
        self.assertIn("4枚目は 48×32 画素で、中央は白です。", answer)
        self.assertEqual(self.uploads(), 4)
        self.assertFalse(screen.exists(".left-out"))
        posts = [r.get("postData", "") for r in screen.requests if r["url"].endswith("api/jobs/submit")]
        self.assertTrue(posts and all(len(body) < 2000 for body in posts), "質問に画像の中身が入っています")

    def uploads(self) -> int:
        self.screen.page.evaluate("null")
        return sum(r["url"].endswith("api/chat/attachments") for r in self.screen.requests)

    def test_broken_picture(self) -> None:
        """第4回T07：壊れた画像は理由を示して送らず、文章と画像を残す。外せば、残りをそのまま送れる"""
        screen = self.screen
        screen.start()
        good = self.picture("正しい画像.png", BLUE)
        broken = self.folder / "途中で切れた画像.png"
        broken.write_bytes(self.picture("元.png", GREEN).read_bytes()[:-40])
        screen.attach(good, broken)
        screen.send("2枚を比べて")
        screen.see("「途中で切れた画像.png」を使えません。途中で切れているか、壊れています。", ".composer")
        self.assertEqual(screen.draft(), ("2枚を比べて", [good.name, broken.name]))
        self.assertEqual(self.received(), [])
        screen.expect_refusals(1, 400)
        screen.click(".attachment:nth-child(2) button")
        screen.act("submit-chat")
        self.assertIn("1枚目は 48×32 画素で、中央は青です。 メッセージは「2枚を比べて」でした。", screen.answers(1)[0])


class Inputs(LiveTest):
    def test_detail_values_in_the_simple_view(self) -> None:
        """第4回T05：詳細で変えた値は、簡易に戻って送っても、そのまま届く。0は「指定なし」に置き換わらない"""
        screen = self.screen
        screen.start()
        screen.view("chat", "detail")
        for name, value in {"temperature": "0", "top_p": "0.5", "top_k": "0", "max_tokens": "64"}.items():
            screen.fill(f"#chat-{name}", value)
        screen.fill("#chat-system", "短く、やさしい日本語で答えてください。")
        screen.view("chat", "simple")
        self.assertIn("5件", screen.text(".composer"))
        screen.ask("水はなぜ透明ですか", 1)
        [row] = self.received()
        wanted = {"temperature": 0, "top_p": 0.5, "top_k": 0, "max_tokens": 64}
        self.assertEqual({key: row["settings"][key] for key in wanted}, wanted)
        self.assertEqual(
            [(m["role"], m["text"]) for m in row["messages"]],
            [("system", "短く、やさしい日本語で答えてください。"), ("user", "水はなぜ透明ですか")],
        )
        # まとめて戻すと、初期値で送る
        screen.view("chat", "detail")
        screen.act("reset-all-chat")
        screen.ask("もう一度", 2)
        last = self.received()[-1]
        defaults = {"temperature": 1, "top_p": 0.95, "top_k": 64, "max_tokens": 2048}
        self.assertEqual({key: last["settings"][key] for key in defaults}, defaults)
        self.assertEqual([m["role"] for m in last["messages"]], ["user", "assistant", "user"])

    def test_refused_input_stays(self) -> None:
        """第4回T05：範囲外と文脈枠の超過は、理由を示して送らず、文章と画像を残す。直せばそのまま送れる"""
        screen = self.screen
        screen.start()
        screen.view("chat", "detail")
        screen.fill("#chat-max_tokens", "9000")
        screen.attach(self.picture("図.png", BLUE))
        screen.send("この図を説明して")
        screen.see("64〜8,192", "#chat-max_tokens-row")
        self.assertEqual(screen.sent("jobs/submit"), [])
        # 範囲の中の上限でも、質問が入る分が残らない
        screen.fill("#chat-max_tokens", "8192")
        screen.act("submit-chat")
        screen.see("文脈枠", "#chat-max_tokens-row")
        self.assertIn("8,192", screen.text("#chat-max_tokens-error"))
        self.assertEqual(screen.draft(), ("この図を説明して", ["図.png"]))
        self.assertEqual(self.received(), [])
        screen.expect_refusals(1, 400)
        screen.fill("#chat-max_tokens", "1024")
        screen.act("submit-chat")
        self.assertIn("中央は青です", screen.answers(1)[0])
        self.assertEqual(screen.draft(), ("", []))

    def test_one_generation(self) -> None:
        """第4回T08：続けて押しても、返事が届かなくても、生成は1度だけ。入力は、受け付けを確かめてから消える"""
        screen, page = self.screen, self.screen.page
        screen.start()
        screen.type("#chat-message", "続けて押す")
        screen.act("submit-chat", times=4)
        screen.answers(1)
        self.assertEqual(len(self.received()), 1)

        # 返事が1度届かないだけなら、同じ依頼番号で自動で確かめ直す
        page.evaluate(_LOSE_REPLIES % 1)
        screen.ask("返事が1度だけ届かない", 2)
        sent = [request["request_id"] for request in screen.sent("jobs/submit")]
        self.assertEqual(sent[1], sent[2])
        self.assertEqual(len(self.received()), 2)

        # 確かめられないまま残った入力は、もう一度押すと、同じ依頼として確かめる
        page.evaluate(_LOSE_REPLIES % 2)
        screen.attach(self.picture("届かない.png", GREEN))
        screen.send("返事が2度とも届かない")
        screen.see("送信が受け付けられたかを、確かめられませんでした", ".composer")
        self.assertEqual(screen.draft(), ("返事が2度とも届かない", ["届かない.png"]))
        screen.answers(3)
        screen.act("submit-chat")
        page.wait("document.getElementById('chat-message').value === ''", message="受け付けを確かめて、入力が消える")
        sent = [request["request_id"] for request in screen.sent("jobs/submit")]
        self.assertEqual(len(set(sent[3:])), 1)
        self.assertEqual(len(self.received()), 3)
        self.assertEqual(len(screen.texts(".message-user")), 3)


class Replies(LiveTest):
    behavior = {"first_seconds": 0.3, "piece_seconds": 0.05}

    def test_stop_and_send_again(self) -> None:
        """第4回T09：返答を途中で中断できる。断片は次の会話に混ざらず、待っている質問だけも取り消せる"""
        screen = self.screen
        screen.start()
        screen.send("長い話をして")
        screen.see("【模擬試験", ".message-ai")
        # 返答の途中に書いた次の質問は、順番を待つ
        screen.send("待っている質問")
        screen.see("いまの返答が終わるのを待っています", ".messages")
        self.assertFalse(screen.page.evaluate("!document.querySelector('[data-act=\"new-chat\"]').disabled"))
        screen.act("cancel-waiting")
        screen.see("取り消しました。AIには送っていません。", ".messages")
        screen.type("#chat-message", "書きかけの次の質問")
        screen.act("stop-reply")
        screen.see("中断しました", ".message-ai")
        screen.see("続きの会話には含めません", ".message-ai")
        # 書きかけは消さず、上書きもしない
        self.assertEqual(screen.draft()[0], "書きかけの次の質問")
        self.assertTrue(
            screen.page.evaluate("[...document.querySelectorAll('[data-act=\"restore-question\"]')].every((b) => b.disabled)")
        )
        screen.act("submit-chat")
        self.assertIn("【模擬試験の返答】1回目の質問", screen.answers(2)[-1])
        rows = self.received()
        self.assertEqual([[m["text"] for m in row["messages"]] for row in rows], [["長い話をして"], ["書きかけの次の質問"]])

    def test_failures_and_limits(self) -> None:
        """第4回T09：途中で切れた返答は失敗として示し、送り直せる。長さの上限に達した返答は、そう分かるように示す"""
        screen = self.screen
        screen.start()
        self.behave(reply="cut")
        screen.attach(self.picture("切れる.png", RED))
        shown = screen.ask("途中で切れる質問", 1)
        self.assertIn("返答に失敗しました", shown)
        self.assertIn("この質問と返答は、続きの会話には含めません", shown)
        self.behave(reply="length")
        screen.act("restore-question")
        self.assertEqual(screen.draft(), ("途中で切れる質問", ["切れる.png"]))
        screen.act("submit-chat")
        shown = screen.answers(2)[-1]
        self.assertIn("中央は赤です", shown)
        self.assertIn("上限", shown)
        self.assertNotIn("失敗", shown)
        self.assertEqual([len(row["messages"]) for row in self.received()], [1, 1])

    def test_answer_is_only_text(self) -> None:
        """第4回T09：返答の中のタグ、リンク、画像の指定は文字のまま出し、外へ取りに行かない"""
        text = (
            "<img src='https://example.com/a.png' onerror='alert(1)'><script>document.title='x'</script>\n"
            "![絵](https://example.com/b.png) **太字** <b>タグ</b>"
        )
        self.behave(text=text)
        screen = self.screen
        screen.start()
        screen.ask("タグを返して", 1)
        self.assertEqual(
            screen.page.evaluate("document.querySelector('.message-ai .message-text').textContent"), text
        )
        self.assertEqual(
            screen.page.evaluate("document.querySelectorAll('.message-ai :is(img, script, b, a)').length"), 0
        )


class Following(LiveTest):
    behavior = {"piece_seconds": 0.04}

    def test_newest_line_stays_in_view(self) -> None:
        """第4回T12：返答が伸びても、いちばん新しい行が見える。読み返している間は動かさず、次の質問を送ると下へ移る"""
        screen, page = self.screen, self.screen.page
        page.viewport(1366, 768)
        screen.start()
        screen.attach(self.picture("大きい写真.png", RED, (912, 624)))
        screen.send("一つ目の質問")
        screen.writing(1)
        page.wait(_AT_BOTTOM, timeout=3, message="書いている途中の行が見える")
        screen.answers(1)
        # 窓を一瞬だけ広げて戻しても、読み返しているとは取り違えない
        page.viewport(1366, 1500)
        page.viewport(1366, 768)
        for number in (2, 3):
            screen.send(f"{number}回目の質問")
            screen.writing(number)
            page.wait(_AT_BOTTOM, timeout=3, message="書いている途中の行が見える")
        self.assertTrue(page.evaluate(_LONGER_THAN_SEEN))
        turn_wheel(page, -5000)
        page.wait("document.getElementById('messages').scrollTop === 0", timeout=3)
        screen.answers(3)
        self.assertEqual(page.evaluate("document.getElementById('messages').scrollTop"), 0)
        screen.send("読み返しながらの質問")
        screen.writing(4)
        page.wait(_AT_BOTTOM, timeout=3, message="送った質問と、その返答が見える")
        screen.answers(4)
        self.assertTrue(page.evaluate(_AT_BOTTOM))


class NotInstalled(LiveTest):
    installed = False

    def test_nothing_starts(self) -> None:
        """第4回T03：モデルを置いていなければ「未導入」と示し、次の操作を案内する。起動も入力の送信もできない"""
        screen = self.screen
        for route, place in (("", ".now"), ("ai", ".ai-list"), ("ai/chat", ".column")):
            with self.subTest(page=ROUTES[route]):
                screen.open(route)
                shown = screen.text(place)
                self.assertIn("未導入", shown)
                self.assertIn("モデルの準備（restore.sh model）を行ってください。この画面からは、取得しません。", shown)
                usable = '[data-act="start-chat"]:enabled, [data-act="submit-chat"]:enabled'
                self.assertEqual(screen.texts(usable), [])
        self.audit("未導入")
        self.assertEqual(self.received("start"), [])
        self.assertFalse((self.place / "inference").exists())


class Trouble(LiveTest):
    behavior = {"exit_code": 1, "exit_line": "ggml_cuda: out of memory"}

    def test_failed_start_and_retry(self) -> None:
        """第4回T03：起動に失敗したら、理由と次の操作を示し、返答で補わない。直した後に再試行できる"""
        screen = self.screen
        screen.act("start-chat")
        screen.see("推論サーバーが、起動の途中で終了しました")
        self.assertIn("終了コードは 1 です。", screen.text(".column"))
        self.assertIn("VRAMかメモリーが足りなくなったことを示す記録があります", screen.text(".column"))
        self.assertIn("エラー", screen.text(".now"))
        self.audit("起動の失敗・ホーム")
        for route in ("ai", "ai/chat", "logs"):
            screen.open(route)
            self.audit(f"起動の失敗・{ROUTES[route]}")
        screen.open("ai/chat")
        self.assertEqual(screen.texts('[data-act="submit-chat"]:enabled'), [])
        self.assertIn("エラーのため、いまは使えません", screen.text(".gate"))
        self.behave()
        screen.button("起動を再試行")
        screen.see("利用可能", ".service-head")
        self.assertIn("【模擬試験の返答】", screen.ask("直りましたか", 1))

    def test_screen_from_before_a_restart(self) -> None:
        """第4回T02：管理画面を起動し直す前から開いていた画面の操作は断り、いまの状態を示す。AIは自動で始まらない"""
        self.behave()
        screen = self.screen
        screen.start()
        screen.ask("起動し直す前の質問", 1)
        screen.type("#chat-message", "書きかけ")
        screen.freeze()
        port = self.server.port
        self.server.stop()
        self.server = self.launch(port)
        self.assertEqual(len(self.received("start")), 1)
        screen.act("submit-chat")
        screen.see("管理画面が起動し直された", ".toasts")
        screen.see("いまは起動していません", ".gate")
        self.assertEqual(screen.draft()[0], "書きかけ")
        self.assertEqual(len(self.received("start")), 1)
        self.assertEqual(len(self.received()), 1)
        screen.expect_refusals(1)
        screen.thaw()

    def test_same_address_in_demo_mode(self) -> None:
        """第4回T02：同じ番号でデモが起動したら、実モデル用の画面のままにせず、デモとして開き直す"""
        screen, port = self.screen, self.server.port
        self.server.stop()
        self.server = AppServer(port)
        screen.page.wait("document.querySelector('.strip strong')?.innerText === 'デモ・実機未接続'")
        self.assertIn("デモ", screen.page.evaluate("document.title"))
        screen.forget_lost_connections()
        self.assertEqual(self.received("start"), [])

    def test_lost_connection(self) -> None:
        """第4回T12：接続が切れたら、操作を止めて知らせる。書きかけは残り、つながるとそのまま続けられる"""
        self.behave()
        screen = self.screen
        screen.start()
        screen.attach(self.picture("残る画像.png"))
        screen.type("#chat-message", "残る文章")
        port = self.server.port
        self.server.stop()
        screen.see("管理画面サーバーに接続できません")
        self.assertIn("SSH転送が切れていないか", screen.text(".banner-error"))
        self.assertEqual(screen.texts('[data-act="submit-chat"]:enabled, [data-act="start-chat"]:enabled'), [])
        self.audit("接続が切れた・会話")
        for route in ("", "ai", "files"):
            screen.page.evaluate(f"location.hash = '#/{route}'")
            screen.page.wait(f"document.querySelector('#main h1')?.innerText === {json.dumps(ROUTES[route])}")
            self.assertIn("停止や課金の終了を意味するものではありません", screen.text(".column"))
            self.audit(f"接続が切れた・{ROUTES[route]}")
        self.server = self.launch(port)
        screen.gone(".banner-error")
        screen.page.evaluate("location.hash = '#/ai/chat'")
        screen.act("start-chat")
        screen.see("利用可能", ".service-head")
        self.assertEqual(screen.draft(), ("残る文章", ["残る画像.png"]))
        screen.act("submit-chat")
        self.assertIn("「残る文章」", screen.answers(1)[0])
        screen.forget_lost_connections()


class OnlyChat(LiveTest):
    def test_other_ais_and_the_pod(self) -> None:
        """第4回T10：ほかの4つのAIは「未接続」で、起動も入力もできない。Podの停止、予約、料金の見本は出さない"""
        screen = self.screen
        screen.open("ai")
        states = screen.ai_states
        self.assertEqual(states.pop("会話・画像認識"), "停止中")
        self.assertEqual(states, dict.fromkeys(("音声読み上げ", "画像生成・編集", "楽曲", "採譜"), "未接続"))
        self.assertEqual(screen.texts('.ai-list [data-act^="start-"]'), ["起動"])
        for route in ("ai/tts", "ai/image", "ai/music", "ai/score"):
            with self.subTest(page=ROUTES[route]):
                screen.open(route)
                self.assertIn("未接続", screen.text(".service-head"))
                self.assertIn("実モデル用の画面では、まだ接続していません", screen.text(".gate"))
                self.assertEqual(screen.texts("#main :is(form, input, textarea, button)"), [])
                self.audit(ROUTES[route], themes=("light",))
        for route in ("", "ai", "files", "logs", "settings"):
            with self.subTest(page=ROUTES[route]):
                screen.open(route)
                shown = screen.text("body")
                self.assertNotRegex(shown, r"\$|米ドル|デモ結果|試験ツール|Podの停止を試す")
                self.assertFalse(screen.exists('[data-act="stop-pod"], [data-act="tools"], #tools'))
        screen.open()
        self.assertIn("未取得", screen.text(".billing"))
        self.assertIn(NOTICE, screen.text(".billing"))
        screen.start()
        screen.end()
        for route in ("", "ai", "ai/chat"):
            screen.open(route)
            self.assertIn(NOTICE, screen.text(".column"))


class LookPc(LiveTest):
    size = (1366, 768, False)

    def test_nothing_is_cut_off(self) -> None:
        """第4回T12：1,366px幅の明暗で、停止中から返答、中断、終了の確認まで、欠けや見分けにくい文字がない"""
        self.walk()

    def walk(self) -> None:
        screen, page = self.screen, self.screen.page
        width, height, mobile = self.size
        page.viewport(width, height, mobile=mobile)
        for route, title in ROUTES.items():
            screen.open(route)
            self.audit(f"停止中・{title}")

        self.behave(load_seconds=60)
        screen.open("ai/chat")
        screen.act("start-chat")
        screen.see("読込中", ".service-head")
        self.audit("読込中・会話")
        for route in ("ai", ""):
            screen.open(route)
            self.audit(f"読込中・{ROUTES[route]}")
        screen.act("end-ai")
        screen.see("起動をやめますか？", "dialog")
        self.audit("読込中・起動をやめる確認")
        screen.act("confirm-end")
        screen.see("停止中", ".now")

        self.behave(first_seconds=0.3, piece_seconds=0.05)
        screen.start()
        for route in ("", "ai"):
            screen.open(route)
            self.audit(f"利用可能・{ROUTES[route]}")
        screen.open("ai/chat")
        memo = self.folder / "とても長い名前の、画像ではないファイル（2027年1月の記録・確認用の控え）.txt"
        memo.write_text("メモ", encoding="utf-8")
        page.evaluate("document.getElementById('chat-images').removeAttribute('accept')")
        photo = self.picture("とても長い名前の写真（2027年1月1日の朝に撮影した初日の出・その1）.png", RED, (640, 480))
        screen.attach(photo, self.picture("2枚目.png", BLUE, (300, 900)), memo)
        screen.type("#chat-message", "長い文章も折り返して表示します。" * 12)
        screen.see("添付していません", ".left-out")
        self.audit("送信前・画像と案内")
        screen.act("submit-chat")
        screen.answers(1)
        self.audit("返答の後")
        self.behave(first_seconds=0.3, piece_seconds=0.5)
        screen.send("中断する質問")
        screen.writing(2)
        screen.send("待っている質問")
        screen.see("いまの返答が終わるのを待っています", ".messages")
        self.audit("返答の途中と、待っている質問")
        screen.act("end-ai")
        screen.see("返答の途中です", "dialog")
        self.audit("返答の途中・終了の確認")
        screen.act("dialog-back")
        screen.gone("dialog")
        screen.act("cancel-waiting")
        screen.act("stop-reply")
        screen.see("中断しました", ".messages")
        self.behave(reply="cut")
        screen.send("失敗する質問")
        screen.see("返答に失敗しました", ".messages")
        self.behave(reply="length")
        screen.view("chat", "detail")
        screen.fill("#chat-temperature", "9")
        screen.send("長さの上限に達する質問")
        screen.see("範囲", "#chat-temperature-row")
        self.audit("失敗、中断、詳細、誤り")
        screen.fill("#chat-temperature", "0.3")
        screen.act("submit-chat")
        screen.see("上限", ".message-ai:last-child")
        screen.click(".message-ai:last-child summary")
        self.audit("長さの上限と、この返答の設定")
        for route in ("", "logs", "files"):
            screen.open(route)
            self.audit(f"利用中・{ROUTES[route]}")
        screen.open("ai/chat")
        screen.act("new-chat")
        screen.see("新しい会話を始めますか？", "dialog")
        self.audit("新しい会話の確認")
        screen.act("dialog-back")
        screen.gone("dialog")
        screen.act("end-ai")
        screen.see("終了しますか？", "dialog")
        self.audit("終了の確認")
        screen.act("confirm-end")
        screen.see("停止中", ".service-head")
        self.audit("終了の後")


class LookPhone(LookPc):
    size = (390, 844, True)

    def test_nothing_is_cut_off(self) -> None:
        """第4回T12：390px幅の明暗で、停止中から返答、中断、終了の確認まで、欠けや見分けにくい文字がない"""
        self.walk()


class DefaultIsDemo(FileTest):
    def test_five_features_stay_on_this_pc(self) -> None:
        """第4回T01：何も指定しない起動はデモのまま。5つの機能を操作しても画像の中身を送らず、保存の判定も変わらない"""
        screen, page = self.screen, self.screen.page
        self.assertEqual(screen.text(".strip strong"), "デモ・実機未接続")
        photo = self.make_file("写真.png", "images/landscape_1.png")
        sound = self.make_file("録音.wav", "audio/voice_low.wav")
        steps = {
            "chat": lambda: (page.set_files("#chat-images", [photo]), screen.type("#chat-message", "何が写っていますか")),
            "tts": lambda: screen.type("#tts-text", "おはようございます。"),
            "image": lambda: screen.type("#image-prompt", "山あいの駅"),
            "music": lambda: screen.type("#music-description", "朝の散歩に合う曲"),
            "score": lambda: page.set_files("#score-source", [sound]),
        }
        for service, fill in steps.items():
            with self.subTest(service=service):
                screen.ready(service)
                screen.open(f"ai/{service}")
                fill()
                screen.act(f"submit-{service}")
                screen.settle()
                screen.finish_jobs()
                place = ".messages" if service == "chat" else ".results"
                screen.see("デモ結果", place)
                self.assertIn("未保存", screen.text(f"{place}, .chat-history") + screen.text(".chat-history"))
                act = '[data-act="save-file"]'
                screen.click(f".chat-history {act}" if service == "chat" else f".results {act}")
                screen.see("手元に保存済み", ".chat-history" if service == "chat" else ".results")
        paths = {request["url"].removeprefix(f"{self.server.url}api/") for request in screen.requests}
        self.assertFalse([path for path in paths if path.startswith("chat/")], "実モデル用の経路を使っています")

    def test_newest_line_stays_in_view(self) -> None:
        """第4回T01：デモの会話でも、いちばん新しい行が見え、読み返している間は動かさず、送ると下へ移る"""
        screen, page = self.screen, self.screen.page
        page.viewport(1366, 768)
        screen.ready("chat")
        screen.open("ai/chat")
        for number in range(1, 5):
            screen.type("#chat-message", f"{number}回目の質問")
            screen.act("submit-chat")
            page.wait("document.querySelector('#chat-message').value === ''")
            page.wait(_AT_BOTTOM, timeout=3, message="送った質問が見える")
            screen.finish_jobs()
            page.wait(_AT_BOTTOM, timeout=3, message="返答の終わりが見える")
            if number == 3:
                self.assertTrue(page.evaluate(_LONGER_THAN_SEEN))
                turn_wheel(page, -5000)
                page.wait("document.getElementById('messages').scrollTop === 0", timeout=3)


if __name__ == "__main__":
    unittest.main()
