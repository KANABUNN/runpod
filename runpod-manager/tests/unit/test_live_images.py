"""実モデル用の画面：添付画像の検査、受付番号、一時保管、推論サーバーへの渡し方。"""

import struct
import unittest
import zlib
from typing import Any

from runpod_manager.backend.gemma.images import check_image
from runpod_manager.core.fields import InvalidInput
from runpod_manager.core.limits import IMAGES, MIB, ImageLimits
from runpod_manager.core.manager import CommandError
from runpod_manager.live.attachments import AttachmentStore, Owner
from tests.live import jpeg, live, png

RED, BLUE, GREEN, YELLOW = (220, 30, 30), (30, 60, 220), (40, 160, 70), (240, 210, 50)


def centers(message: dict[str, Any]) -> list[tuple[int, ...]]:
    """推論サーバーが復号した、各画像の中央の画素。"""
    return [tuple(image["center"]) for image in message["images"]]


class ToTheServer(unittest.TestCase):
    def test_order_and_pixels(self) -> None:
        """第4回T06：同じ名前、同じ大きさでも、絵柄と順序がそのまま届く。逆に送れば、逆に届く"""
        red, blue = png(RED), png(BLUE)
        self.assertEqual(len(red), len(blue))
        with live() as screen:
            screen.start()
            screen.ask_with("順番に色を答えて", ("図.png", red), ("図.png", blue))
            screen.ask_with("順番に色を答えて", ("図.png", blue), ("図.png", red))
            first, second = screen.received("chat")
            one, two = first["messages"][-1], second["messages"][-1]
            self.assertEqual(centers(one), [RED, BLUE])
            self.assertEqual(centers(two), [BLUE, RED])
            self.assertEqual(
                [image["pixels"] for image in two["images"]],
                [image["pixels"] for image in reversed(one["images"])],
            )
            # 画像を選んだ順に並べ、その後ろに本文を置く
            self.assertEqual(one["order"], ["image_url", "image_url", "text"])

    def test_follow_up(self) -> None:
        """第4回T06：画像への追質問では、前の画像を1度だけ渡し、今回の質問には加えない"""
        with live() as screen:
            screen.start()
            screen.ask_with("何が写っていますか", ("図.png", png(RED)))
            job = screen.ask("それを一文で説明して")
            sent = screen.received("chat")[-1]["messages"]
            self.assertEqual([len(message["images"]) for message in sent], [1, 0, 0])
            self.assertEqual(centers(sent[0]), [RED])
            self.assertIn("前に受け取った1枚の画像", screen.reply(job["id"])["text"])

    def test_image_only(self) -> None:
        """第4回T05：本文がなくても、画像があれば送れる。空の本文は加えない"""
        with live() as screen:
            screen.start()
            self.assertEqual(screen.ask_with("", ("図.png", png(GREEN)))["status"], "done")
            [sent] = screen.received("chat")[-1]["messages"]
            self.assertEqual(sent["order"], ["image_url"])

    def test_same_request_again(self) -> None:
        """第4回T08：画像を送り直した再送も、同じ絵柄なら同じ依頼とみなす。違えば断る"""
        with live() as screen:
            screen.start()
            refs = screen.attach(("図.png", png(RED)), request="依頼")
            # 受け付ける前の送り直しには、同じ受付番号を返す
            self.assertEqual(screen.attach(("図.png", png(RED)), request="依頼"), refs)
            question = screen.question("何色ですか", images=refs, request="依頼")
            first = screen.run("jobs/submit", **question)
            self.assertEqual(screen.run("jobs/submit", **question)["data"], first["data"])
            for color, same in ((RED, True), (BLUE, False)):
                again = screen.attach(("図.png", png(color)), request="依頼")
                self.assertNotEqual(again, refs)
                question["params"]["images"] = again
                if same:
                    self.assertEqual(screen.run("jobs/submit", **question)["data"], first["data"])
                else:
                    refused = screen.refused("jobs/submit", **question)
                    self.assertEqual(refused.code, "REQUEST_CHANGED")
            screen.finished(first["data"]["job"])
            self.assertEqual(len(screen.received("chat")), 1)


class References(unittest.TestCase):
    def test_four_and_five(self) -> None:
        """第4回T07：4枚までは受け取り、5枚目は断る"""
        with live() as screen:
            screen.start()
            four = [(f"{n}.png", png(c)) for n, c in enumerate((RED, BLUE, GREEN, YELLOW))]
            refs = screen.attach(*four, request="依頼")
            with self.assertRaises(CommandError) as caught:
                screen.attach(*four, ("5.png", png(RED)), request="依頼")
            self.assertEqual(caught.exception.field, "images")
            question = screen.question("色は", images=[*refs, "A" * 43], request="依頼")
            refused = screen.refused("jobs/submit", **question)
            self.assertIn("4枚まで", refused.message)
            question["params"]["images"] = refs
            screen.finished(screen.run("jobs/submit", **question)["data"]["job"])
            self.assertEqual(centers(screen.received("chat")[-1]["messages"][-1]), [RED, BLUE, GREEN, YELLOW])

    def test_any_name(self) -> None:
        """第4回T07：全角の空白、絵文字、長い名前の画像も断らない。画面に出せない文字だけを取り除く"""
        names = {
            "旅行の写真　その①（海）.png": "旅行の写真　その①（海）.png",
            "家族👨‍👩‍👧とが\u3099いしゅつ.jpg": "家族👨‍👩‍👧とが\u3099いしゅつ.jpg",
            "改行\r\nと\x00\u2028制御.png": "改行と制御.png",
            "\n": "名前のない画像",
        }
        with live() as screen:
            screen.start()
            screen.ask_with("名前は", *((name, png(RED)) for name in names))
            shown = [file["name"] for file in screen.messages[0]["attachments"]]
            self.assertEqual(shown, list(names.values()))
            screen.ask_with("長い名前は", ("長" * 300 + ".png", png(RED)))
            self.assertEqual(screen.messages[2]["attachments"][0]["name"], "長" * 255)

    def test_not_a_reference(self) -> None:
        """第4回T07：URL、ファイルパス、名前だけの指定は受け付けず、取りにも行かない"""
        with live() as screen:
            screen.start()
            for given in (
                ["https://example.com/a.png"],
                ["data:image/png;base64,AAAA"],
                ["/workspace/settings/secret.png"],
                [{"name": "a.png", "size": 10}],
                [{"url": "http://127.0.0.1:8080/"}],
                "A" * 43,
            ):
                with self.subTest(given):
                    question = screen.question("これは", images=[])
                    question["params"]["images"] = given
                    refused = screen.refused("jobs/submit", **question)
                    self.assertEqual((refused.code, refused.field), ("INVALID_INPUT", "images"))
            self.assertEqual(screen.received("count"), [])

    def test_someone_elses(self) -> None:
        """第4回T07：別の画面、別の送信、でたらめな受付番号では、画像を使えない"""
        with live() as screen:
            screen.start()
            [ref] = screen.attach(("図.png", png(RED)), request="依頼")
            self.assertGreaterEqual(len(ref), 43)
            for change in (
                {"session": "ほかの画面"},
                {"request_id": "ほかの送信"},
                {"params": {**screen.question("これは")["params"], "images": ["B" * 43]}},
            ):
                with self.subTest(change):
                    question = screen.question("これは", images=[ref], request="依頼") | change
                    refused = screen.refused("jobs/submit", **question)
                    self.assertEqual((refused.code, refused.field), ("ATTACHMENT_GONE", "images"))
            self.assertEqual(screen.received("count"), [])
            # 持ち主は、そのまま使える
            self.assertEqual(
                screen.ask("これは", images=[ref], request="依頼")["status"], "done"
            )
            # 質問に使った番号は、別の質問では使えない
            self.assertEqual(
                screen.refused("jobs/submit", **screen.question("次", images=[ref])).code,
                "ATTACHMENT_GONE",
            )

    def test_nothing_is_left(self) -> None:
        """第4回T07：取り消し、失敗、会話の終わりの後に、画像が残らない。記録とファイルにも残さない"""
        with live() as screen:
            screen.start()
            store, engine = screen.runtime.attachments, screen.runtime.backend.engine
            screen.attach(("秘密の名前.png", png(RED)), request="やめた送信")
            self.assertGreater(store.held_bytes, 0)
            discarded = screen.run(
                "chat/attachments/discard", session=screen.session, request_id="やめた送信"
            )
            self.assertEqual((discarded["data"], store.held_bytes), ({"discarded": 1}, 0))
            # 返答が失敗した質問の画像は、会話に加わらない
            screen.behave(reply="cut")
            screen.ask_with("これは", ("秘密の名前.png", png(RED)))
            self.assertEqual((store.held_bytes, engine.image_bytes()), (0, 0))
            # 成功した質問の画像は、会話が続く間だけ、1つだけ持つ
            screen.behave()
            screen.ask_with("これは", ("秘密の名前.png", png(RED)))
            self.assertEqual((store.held_bytes, engine.image_bytes()), (0, len(png(RED))))
            screen.start_over()
            self.assertEqual(engine.image_bytes(), 0)
            self.assertNotIn("秘密の名前", str(screen.logs))
            written = [path for path in screen.place.rglob("*") if path.is_file()]
            self.assertGreater(len(written), 5)
            for path in written:
                self.assertNotIn(b"\x89PNG", path.read_bytes(), path)

    def test_closing_forgets_images(self) -> None:
        """第4回T07：管理画面を終えると、送信前の画像も手放す"""
        with live() as screen:
            screen.start()
            screen.attach(("図.png", png(RED)), request="依頼")
            screen.close()
            self.assertEqual(screen.runtime.attachments.held_bytes, 0)

    def test_not_before_the_start(self) -> None:
        """第4回T10：AIが動いていない間は、画像を受け取らない"""
        with live() as screen:
            with self.assertRaises(CommandError) as caught:
                screen.attach(("図.png", png(RED)), request="依頼")
            self.assertIn("起動すると実行できます", caught.exception.message)


class Store(unittest.TestCase):
    """一時保管だけを、時計と上限を変えて確かめる。"""

    def setUp(self) -> None:
        self.now, self.used = 0.0, 0
        self.limits = ImageLimits(
            count=3, file_bytes=MIB, request_bytes=5000, request_pixels=1200, held_bytes=MIB, keep_seconds=60
        )
        self.store = AttachmentStore(self.limits, lambda: self.now, lambda: self.used)
        self.me = Owner("画面", "送信")

    def image(self, color: tuple[int, int, int] = RED, width: int = 20, height: int = 20) -> Any:
        return check_image("図.png", png(color, width, height), IMAGES)

    def refused(self, code: str, *call: Any) -> CommandError:
        with self.assertRaises(CommandError) as caught:
            call[0](*call[1:])
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_expiry(self) -> None:
        """第4回T07：時間の過ぎた画像は捨て、その受付番号では使えない"""
        ref = self.store.add(self.me, 0, self.image())
        self.now = 59
        self.assertEqual(len(self.store.find(self.me, [ref])), 1)
        self.now = 61
        refused = self.refused("ATTACHMENT_GONE", self.store.find, self.me, [ref])
        self.assertIn("もう一度送信", refused.message)
        self.assertEqual(self.store.held_bytes, 0)

    def test_totals(self) -> None:
        """第4回T07：1回の質問の枚数、合計の大きさ、合計の画素数を超えた分は断る"""
        for position in range(3):
            self.store.add(self.me, position, self.image())
        self.refused("TOO_LARGE", self.store.add, Owner("画面", "次"), 0, self.image(RED, 40, 31))
        self.refused("TOO_MANY", self.store.add, self.me, 3, self.image())
        wide = Owner("画面", "大きい")
        self.store.add(wide, 0, self.image(RED, 1, 1100))
        refused = self.refused("TOO_LARGE", self.store.add, wide, 1, self.image(RED, 1, 110))
        self.assertIn("画素", refused.message)

    def test_shelf(self) -> None:
        """第4回T07：一時保管の合計には、受け取っている途中の分と、会話で使っている分も数える"""
        self.used = MIB - 3000
        with self.store.room_for(2000):
            refused = self.refused("IMAGES_FULL", self.store.room_for(1001).__enter__)
            self.assertIn("新しい会話", refused.message)
            with self.store.room_for(1000):
                self.assertEqual(self.store.held_bytes, 3000)
        self.assertEqual(self.store.held_bytes, 0)

    def test_another_image_at_the_same_place(self) -> None:
        """第4回T08：同じ送信の同じ位置に、違う画像が届いたら、取り違えずに断る"""
        self.store.add(self.me, 0, self.image(RED))
        self.refused("REQUEST_CHANGED", self.store.add, self.me, 0, self.image(BLUE))


class Checks(unittest.TestCase):
    """画像の中身の検査。"""

    def refused(self, data: bytes, word: str, limits: ImageLimits = IMAGES) -> None:
        with self.assertRaises(InvalidInput) as caught:
            check_image("図.png", data, limits)
        self.assertIn(word, str(caught.exception))
        self.assertEqual(caught.exception.field, "images")

    def test_good(self) -> None:
        """第4回T07：正しいJPEGとPNGの種類と寸法を、中身から読み取る"""
        found = check_image("写真.txt", png(RED, 31, 17), IMAGES)
        self.assertEqual((found.mime, found.width, found.height), ("image/png", 31, 17))
        found = check_image("写真.png", jpeg(640, 480), IMAGES)
        self.assertEqual((found.mime, found.width, found.height, found.turned), ("image/jpeg", 640, 480, False))
        self.assertTrue(check_image("縦.jpg", jpeg(orientation=6), IMAGES).turned)
        self.assertFalse(check_image("横.jpg", jpeg(orientation=1), IMAGES).turned)

    def test_every_kind_of_png(self) -> None:
        """第4回T07：色の種類、ビット数、段階表示の違うPNGを、寸法どおりに受け取る"""
        for color, samples, depths in ((0, 1, (1, 2, 4, 8, 16)), (2, 3, (8, 16)), (4, 2, (8, 16)), (6, 4, (8, 16))):
            for depth in depths:
                row = 1 + -(-13 * samples * depth // 8)
                with self.subTest(color=color, depth=depth):
                    data = self.raw_png(13, 7, depth, color, zlib.compress(bytes(row * 7)))
                    self.assertEqual(check_image("図", data, IMAGES).height, 7)
        # Adam7。8×8では、7つの段階に分かれる
        passes = ((1, 1), (1, 1), (2, 1), (2, 2), (4, 2), (4, 4), (8, 4))
        size = sum((1 + width) * height for width, height in passes)
        data = self.raw_png(8, 8, 8, 0, zlib.compress(bytes(size)), interlace=1)
        self.assertEqual(check_image("図", data, IMAGES).width, 8)

    @staticmethod
    def raw_png(width: int, height: int, depth: int, color: int, packed: bytes, interlace: int = 0) -> bytes:
        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

        header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", packed) + chunk(b"IEND", b"")

    def test_disguised(self) -> None:
        """第4回T07：名前や種類が画像でも、中身がJPEGやPNGでなければ断る"""
        for data in (b"GIF89a" + bytes(50), b"<html></html>", b"RIFF\0\0\0\0WEBPVP8 ", b"%PDF-1.7", b"\0" * 100):
            with self.subTest(data[:6]):
                self.refused(data, "JPEGでもPNGでもありません")

    def test_broken(self) -> None:
        """第4回T07：壊れた画像、途中で切れた画像を断る"""
        good = png(RED)
        flipped = bytearray(good)
        flipped[60] ^= 1
        self.refused(bytes(flipped), "壊れています")
        for length in (9, 30, len(good) // 2, len(good) - 5):
            with self.subTest(length=length):
                self.refused(good[:length], "壊れています")
        photo = jpeg()
        for length in (4, 30, len(photo) - 1):
            with self.subTest(jpeg=length):
                with self.assertRaises(InvalidInput):
                    check_image("写真.jpg", photo[:length], IMAGES)

    def test_sizes_that_do_not_match(self) -> None:
        """第4回T07：小さく見せて大きく展開される画像、寸法と中身が合わない画像を断る"""
        bomb = zlib.compress(bytes(50 * MIB), 9)
        self.assertLess(len(bomb), 64 * 1024)
        self.refused(self.raw_png(10, 10, 8, 2, bomb), "縦横の大きさと合いません")
        self.refused(self.raw_png(100, 100, 8, 2, zlib.compress(bytes(50))), "途中で切れているか")
        self.refused(self.raw_png(5000, 5000, 8, 2, b""), "1,600万画素")
        self.refused(self.raw_png(20000, 1, 8, 2, b""), "1辺")
        self.refused(self.raw_png(0, 10, 8, 2, b""), "縦横の大きさ")
        self.refused(jpeg(5000, 5000), "1,600万画素")

    def test_trailing_data(self) -> None:
        """第4回T07：画像の終わりの後ろに付いた余分なデータは、推論サーバーへ渡さない"""
        for good in (png(RED), jpeg()):
            found = check_image("図", good + b"<script>secret</script>", IMAGES)
            self.assertEqual(found.data, good)


if __name__ == "__main__":
    unittest.main()
