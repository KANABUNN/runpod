"""合格条件 T09〜T12：各AIの「簡易」と「詳細」の入力画面を、実際のChromeで確かめる。"""

import json
import random
import re
import unicodedata
import unittest
from typing import Any

from runpod_manager.core.fields import ChoiceField, Field, FileField, Form, NumberField, TextField
from runpod_manager.core.forms import FORMS, InvalidInput, parse_job
from tests.e2e.test_acceptance import FileTest

JAPANESE = re.compile("[ぁ-んァ-ヶ一-龠]")

# 選び方によって現れる項目を、すべて見るための選択
VARIANTS: dict[str, list[tuple[str, str]]] = {
    "tts": [("tts-voice_source", way) for way in ("preset", "caption", "reference")],
    "image_edit": [("image-size", way) for way in ("auto", "custom")],
}


def dom_id(form: Form, key: str) -> str:
    """画面での欄の名前。"""
    name = "instruction" if form.id == "image_edit" and key == "prompt" else key
    return f"{form.service}-{name}"


# 見えている項目と、その説明。隠れている文字や、つぶれている文字は含めない
_ROWS = """
(() => {
  const seen = (el) => {
    const shown = el?.checkVisibility({ visibilityProperty: true, opacityProperty: true });
    return shown && el.getBoundingClientRect().height > 10 ? el.innerText.trim() : '';
  };
  return [...document.querySelectorAll('.item')].filter((row) => row.checkVisibility()).map((row) => {
    const part = (selector) => seen(row.querySelector(selector));
    return {
      id: row.id.replace(/-row$/, ''),
      name: part('.item-name'),
      summary: part('.item-summary'),
      example: part('.item-example'),
      range: part('.item-range'),
      trend: part('.item-trend'),
      notes: [...row.querySelectorAll('.pill-note, .item-note')].map(seen),
      more: part('.more summary'),
    };
  });
})()
"""


class DetailTest(FileTest):
    def show(self, form: Form, view: str | None = None) -> None:
        """その入力画面を開く。画像は、作り方も選ぶ。"""
        self.screen.open(f"ai/{form.service}")
        if form.service == "image":
            self.screen.choose("image-mode", form.id.removeprefix("image_"))
        if view:
            self.screen.view(form.service, view)

    def value(self, selector: str) -> str:
        return self.screen.page.evaluate(f"document.querySelector({json.dumps(selector)}).value")

    def chosen(self, name: str) -> str:
        """いま選ばれている選択肢。"""
        return self.value(f'input[name="{name}"]:checked')

    @property
    def focused(self) -> str:
        return self.screen.page.evaluate("document.activeElement.id || document.activeElement.name")

    @property
    def last_params(self) -> dict[str, Any]:
        return self.screen.sent("jobs/submit")[-1]["params"]

    def settings_shown(self, within: str) -> dict[str, str]:
        """「今回の設定」や「この依頼の設定」に見えている、項目名と値。"""
        self.screen.click(f"{within} .run-settings > summary")
        pairs = self.screen.page.evaluate(
            f"[...document.querySelectorAll({json.dumps(within)} + ' .run-settings[open] .setting-list > div')]"
            ".map((row) => [row.querySelector('dt').innerText, row.querySelector('dd > span').innerText])"
        )
        self.screen.click(f"{within} .run-settings > summary")
        return dict(pairs)


# --- T09：どの項目も、専門知識なしで分かる --------------------------------


class T09Explained(DetailTest):
    def test_every_item_is_explained(self) -> None:
        """T09：5つの用途（画像は新規と編集）の全入力項目に、日本語の名前と説明が常に見えている"""
        for form in FORMS.values():
            with self.subTest(form=form.id):
                self.show(form)
                # はじめは簡易。現行の入力だけが並ぶ
                self.assertEqual(self.chosen(f"{form.service}-view"), "simple")
                simple = [dom_id(form, f.key) for f in form.fields if not f.advanced]
                self.assertEqual([row["id"] for row in self.rows()], simple)
                self.screen.view(form.service, "detail")
                found: set[str] = set()
                for name, value in VARIANTS.get(form.id, [("", "")]):
                    if name:
                        self.screen.choose(name, value)
                    found |= self.check_items(form)
                self.assertEqual(found, {f.key for f in form.fields}, "詳細に出てこない項目があります")
                # 次の用途を「簡易」から始める（画像の新規と編集は、表示の選択を共有する）
                self.screen.view(form.service, "simple")

    def rows(self) -> list[dict[str, Any]]:
        return self.screen.page.evaluate(_ROWS)

    def check_items(self, form: Form) -> set[str]:
        rows = {row["id"]: row for row in self.rows()}
        found = set()
        for f in form.fields:
            row = rows.get(dom_id(form, f.key))
            if row is None:
                continue
            found.add(f.key)
            with self.subTest(form=form.id, item=f.key):
                self.check_item(f, row)
                self.check_spoken(f, row["id"])
        return found

    def check_item(self, f: Field, row: dict[str, Any]) -> None:
        self.assertTrue(row["name"].startswith(f.label))
        self.assertRegex(row["name"], JAPANESE)
        self.assertEqual(row["summary"], f.summary)
        self.assertRegex(row["summary"], JAPANESE)
        self.assertIn("詳細説明", row["more"])
        if isinstance(f, NumberField):
            self.assertIn(f"範囲：{f.range_text}{f.unit}", row["range"])
            self.assertIn("初期値：", row["range"])
            for text in (f.trend,) if f.trend else ("大きくすると", f.up, "小さくすると", f.down):
                self.assertIn(text, row["trend"])
        elif isinstance(f, ChoiceField):
            # 候補の多い「調」だけは一覧から選ぶ形で、選んでいるものの説明を出す
            notes = [c.note for c in f.choices]
            self.assertEqual(row["notes"], notes if len(notes) <= 8 else notes[:1])
        elif isinstance(f, TextField):
            self.assertEqual(row["example"], f"入力例：{f.example}")

    def check_spoken(self, f: Field, row: str) -> None:
        """読み上げソフトでも、入力欄に着いたときに名前と説明が伝わる。"""
        controls = [
            node
            for node in self.screen.page.spoken(f"#{row}-row")
            if node["role"] in ("textbox", "radiogroup", "combobox", "button")
            and f.label in node["name"]
            and "".join(f.summary.split()) in "".join(node["description"].split())
        ]
        self.assertTrue(controls, "名前と説明の結び付いた入力欄がありません")

    def test_explanations_by_keyboard(self) -> None:
        """T09：キーボードだけで、詳細への切り替え、詳しい説明の表示、数値の変更ができる"""
        page = self.screen.page
        self.show(FORMS["tts"])
        self.tab_to("el.name === 'tts-view'")
        page.press("ArrowRight")
        self.screen.see("標準のままでも使えます", ".detail")
        self.tab_to("el.matches('#tts-speed-row summary')")
        body = "#tts-speed-row .more-body"
        self.assertFalse(self.screen.exists(body))
        page.press("Enter")
        speed = FORMS["tts"].find("speed")
        self.screen.see(speed.detail, body)
        self.assertIn(speed.original, self.screen.text(body))
        self.assertIn(speed.basis, self.screen.text(body))
        page.press("Enter")
        self.assertFalse(self.screen.exists(body))
        page.evaluate("document.getElementById('tts-speed').focus()")
        page.press("ArrowUp")
        self.assertEqual(self.value("#tts-speed"), "1.05")
        # 数値の欄でEnterを押しても、処理は始まらない
        page.press("Enter")
        self.assertEqual(self.screen.sent("jobs/submit"), [])

    def tab_to(self, condition: str) -> None:
        page = self.screen.page
        for _ in range(120):
            if page.evaluate(f"((el) => Boolean({condition}))(document.activeElement)"):
                return
            page.press("Tab")
        self.fail(f"Tabキーで移動できません：{condition}")

    def test_explanations_by_touch(self) -> None:
        """T09：スマートフォンの幅で、指で触れて詳細と詳しい説明を開き、数値と選択を変えられる"""
        screen, page = self.screen, self.screen.page
        page.viewport(390, 844, mobile=True)
        self.show(FORMS["image_new"])
        screen.tap('input[name="image-view"][value="detail"]')
        screen.see("標準のままでも使えます", ".detail")
        screen.tap("#image-steps-row summary")
        screen.see("標準は25回です", "#image-steps-row .more-body")
        screen.tap('[aria-label="「生成ステップ数」を大きくする"]')
        page.wait("document.querySelector('#image-steps').value === '30'")
        screen.tap('input[name="image-seed-auto"][value="fixed"]')
        page.wait("document.querySelector('#image-seed')?.value === '1234'")


# --- T10：切り替えや移動で、入力が消えず混ざらない ---------------------------


class T10Kept(DetailTest):
    def visit(self, service: str) -> None:
        """「AI一覧」を通って、別のAIの画面へ移る。"""
        self.screen.go("AI一覧")
        self.screen.open(f"ai/{service}")

    def picture_shown(self, name: str, within: str) -> None:
        """選んだ画像が、実際に読み込めて見えている。"""
        self.screen.page.wait(
            f"document.querySelector('{within} img')?.complete"
            f" && document.querySelector('{within} img').naturalWidth > 0"
        )
        self.assertIn(name, self.screen.text(within))

    def test_drafts_are_kept_and_not_mixed(self) -> None:
        """T10：文章・添付・数値を変えて、簡易と詳細の往復、別のAI、画像の新規と編集を行き来しても残る"""
        screen, page = self.screen, self.screen.page
        source = self.make_file("元の写真.png", "images/portrait_1.png")
        photo = self.make_file("質問の画像.png", "images/landscape_2.png")
        voice = self.make_file("参考の声.wav", "audio/voice_low.wav")

        self.show(FORMS["image_edit"], "detail")
        page.set_files("#image-source", [source])
        screen.type("#image-instruction", "空だけを夕焼けに変える")
        screen.fill("#image-steps", "30")
        screen.choose("image-size", "custom")
        screen.fill("#image-width", "1536")
        screen.choose("image-mode", "new")
        screen.type("#image-prompt", "山あいの駅")
        screen.choose("image-size", "portrait")
        screen.fill("#image-steps", "12")
        screen.fill("#image-cfg", "2.5")

        self.visit("tts")
        screen.type("#tts-text", "おはようございます。")
        screen.view("tts", "detail")
        screen.choose("tts-voice_source", "caption")
        screen.type("#tts-voice_text", "少し低めの声")
        screen.choose("tts-voice_source", "reference")
        page.set_files("#tts-voice_file", [voice])
        screen.fill("#tts-speed", "1.2")

        self.visit("chat")
        page.set_files("#chat-images", [photo])
        screen.type("#chat-message", "この画像を説明して")
        screen.view("chat", "detail")
        screen.type("#chat-system", "短く答える")
        screen.fill("#chat-temperature", "0.3")

        for view in ("simple", "detail", "simple", "detail"):
            for service in ("chat", "tts", "image"):
                self.visit(service)
                screen.view(service, view)
        self.visit("chat")
        self.assertEqual(self.value("#chat-message"), "この画像を説明して")
        self.picture_shown(photo.name, ".attachments")
        self.assertEqual(self.value("#chat-system"), "短く答える")
        self.assertEqual(self.value("#chat-temperature"), "0.3")
        self.assertIn("2件変更中", screen.text(".detail-head"))

        self.visit("tts")
        self.assertEqual(self.value("#tts-text"), "おはようございます。")
        self.assertEqual(self.chosen("tts-voice_source"), "reference")
        page.wait("document.querySelector('#tts-voice_file-row audio').readyState >= 1")
        self.assertIn(voice.name, screen.text("#tts-voice_file-row"))
        self.assertEqual(self.value("#tts-speed"), "1.2")
        screen.choose("tts-voice_source", "caption")
        self.assertEqual(self.value("#tts-voice_text"), "少し低めの声")

        self.visit("image")
        self.assertEqual(self.chosen("image-mode"), "new")
        self.assertEqual(self.value("#image-prompt"), "山あいの駅")
        self.assertEqual(self.chosen("image-size"), "portrait")
        self.assertEqual(self.value("#image-width"), "832")
        self.assertEqual(self.value("#image-steps"), "12")
        self.assertEqual(self.value("#image-cfg"), "2.5")
        screen.choose("image-mode", "edit")
        self.picture_shown(source.name, ".source-file")
        self.assertEqual(self.value("#image-instruction"), "空だけを夕焼けに変える")
        self.assertEqual(self.value("#image-width"), "1536")
        self.assertEqual(self.value("#image-steps"), "30")
        self.assertEqual(self.value("#image-cfg"), "1.0")

        # 触っていない用途には、何も入っていない
        for service in ("music", "score"):
            self.visit(service)
            self.assertEqual(self.chosen(f"{service}-view"), "simple")
            screen.view(service, "detail")
            self.assertIn("すべて初期値", screen.text(".detail-head"))
        self.assertEqual(self.value("#score-source"), "")

    def test_drafts_survive_a_real_switch(self) -> None:
        """T10：AI一覧から別のAIへ実際に切り替え、もう一度戻っても、書きかけの画像の依頼が残っている"""
        screen, page = self.screen, self.screen.page
        source = self.make_file("湖の写真.png", "images/landscape_2.png")
        screen.ready("image")
        self.open_from_list("image")
        screen.choose("image-mode", "edit")
        page.set_files("#image-source", [source])
        screen.type("#image-instruction", "空を青くする")
        screen.view("image", "detail")
        screen.fill("#image-steps", "35")

        self.switch_from_list("tts")
        self.assertEqual(self.chosen("tts-view"), "simple")
        screen.type("#tts-text", "こんにちは")

        self.switch_from_list("image")
        self.assertEqual(self.chosen("image-view"), "detail")
        self.assertEqual(self.chosen("image-mode"), "edit")
        self.picture_shown(source.name, ".source-file")
        self.assertEqual(self.value("#image-instruction"), "空を青くする")
        self.assertEqual(self.value("#image-steps"), "35")
        screen.act("submit-image")
        screen.see("画像編集「湖の写真.png」", ".results")
        self.assertEqual(self.last_params["steps"], 35)

    def open_from_list(self, service: str) -> None:
        self.screen.go("AI一覧")
        self.screen.click(f'.ai-row a[href="#/ai/{service}"]')
        self.screen.page.wait(f"document.querySelector('input[name=\"{service}-view\"]')")

    def switch_from_list(self, service: str) -> None:
        self.screen.go("AI一覧")
        self.screen.act(f"start-{service}")
        self.screen.act("confirm-switch")
        self.screen.gone("dialog")
        self.server.post("demo/advance", seconds=20)
        self.open_from_list(service)

    def test_same_box_while_switching(self) -> None:
        """T10：表示を切り替えても同じ入力欄が残り、カーソルの位置、会話、結果も変わらない"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"])
        screen.type("#chat-message", "はじめまして")
        screen.act("submit-chat")
        screen.finish_jobs()
        screen.see("定型文です。", ".messages")
        conversation = screen.text(".messages")
        screen.type("#chat-message", "書きかけの文章")
        page.evaluate(
            "window.box = document.getElementById('chat-message'); box.setSelectionRange(2, 4); null"
        )
        for view in ("detail", "simple", "detail"):
            screen.view("chat", view)
            state = page.evaluate(
                "[box === document.getElementById('chat-message'), box.value, box.selectionStart, box.selectionEnd]"
            )
            self.assertEqual(state, [True, "書きかけの文章", 2, 4])
            self.assertEqual(screen.text(".messages"), conversation)

        self.server.post("demo/prepare", preset="unsaved")
        self.show(FORMS["image_new"])
        screen.see("デモ結果 画像生成", ".results")
        for view in ("detail", "simple"):
            screen.view("image", view)
            screen.see("デモ結果 画像生成", ".results")


# --- T11：見えている件数と、実際に送る値が一致する ----------------------------


class T11Requests(DetailTest):
    def edit_image(self) -> None:
        """依頼書の操作例の、はじめの部分。"""
        self.show(FORMS["image_edit"], "simple")
        self.source = self.make_file("湖の写真.png", "images/landscape_2.png")
        self.screen.page.set_files("#image-source", [self.source])
        self.screen.fill("#image-instruction", "空だけ夕焼けに変更")

    def test_example_in_the_request(self) -> None:
        """T11：依頼書の操作例。詳細で変えたステップ数を簡易のまま使い、まとめて戻すと標準で実行する"""
        screen = self.screen
        screen.ready("image")
        self.edit_image()
        self.assertFalse(screen.exists(".hidden-settings"))
        screen.view("image", "detail")
        screen.fill("#image-steps", "30")
        screen.view("image", "simple")
        self.assertIn("詳細設定を1件変更中", screen.text(".hidden-settings"))
        self.assertIn("「生成ステップ数」", screen.text(".hidden-settings"))
        self.assertEqual(self.settings_shown(".job-form")["生成ステップ数"], "30回")

        screen.act("submit-image")
        screen.see("画像編集「湖の写真.png」", ".results")
        size = self.source.stat().st_size
        edited = {
            "mode": "edit",
            "source": {"name": "湖の写真.png", "size": size},
            "prompt": "空だけ夕焼けに変更",
            "size": "auto",
            "steps": 30,
            "cfg": 1,
            "seed": None,
        }
        self.assertEqual(self.last_params, edited)
        [job] = screen.state["jobs"]
        self.assertEqual([line["key"] for line in job["settings"] if line["changed"]], ["steps"])
        screen.finish_jobs()

        screen.act("reset-all-image")
        screen.gone(".hidden-settings")
        self.assertIn("湖の写真.png", screen.text(".source-file"))
        self.assertEqual(self.value("#image-instruction"), "空だけ夕焼けに変更")
        screen.act("submit-image")
        screen.page.wait("fetch('api/state').then((r) => r.json()).then((s) => s.jobs.length === 2)")
        self.assertEqual(self.last_params, {**edited, "steps": 25})

    def test_count_and_resets(self) -> None:
        """T11：変更中の件数が実際の依頼と一致し、項目ごと・まとめて戻しても、ほかの入力は変わらない"""
        screen, page = self.screen, self.screen.page
        self.show(FORMS["image_new"], "detail")
        screen.type("#image-prompt", "夜の港")
        screen.fill("#image-steps", "40")
        screen.fill("#image-width", "960")
        self.assertIn("カスタム（960 × 832）", screen.text("#image-size-row"))
        self.assertIn("2件変更中", screen.text(".detail-head"))
        # 形を選び直すと、幅と高さも候補の大きさに戻る
        screen.choose("image-size", "square")
        self.assertEqual((self.value("#image-width"), self.value("#image-height")), ("1024", "1024"))
        self.assertIn("1件変更中", screen.text(".detail-head"))
        # 幅と高さを別の候補と同じ大きさにすると、その候補を選んだことになる
        screen.fill("#image-width", "832")
        screen.fill("#image-height", "1216")
        self.assertEqual(self.chosen("image-size"), "portrait")
        self.assertIn("1件変更中", screen.text(".detail-head"))
        # そのあとは、選んだことになった候補を基準に数え、1項目だけ戻せる
        screen.fill("#image-width", "896")
        self.assertIn("2件変更中", screen.text(".detail-head"))
        screen.act("reset-image-width")
        page.wait("document.querySelector('#image-width').value === '832'")
        self.assertEqual(self.chosen("image-size"), "portrait")
        screen.choose("image-size", "square")

        screen.ready("tts")
        self.show(FORMS["tts"], "detail")
        voice = self.make_file("参考の声.wav", "audio/voice_low.wav")
        screen.type("#tts-text", "おはようございます。")
        screen.choose("tts-voice_source", "reference")
        page.set_files("#tts-voice_file", [voice])
        screen.type("#tts-style_text", "やわらかく")
        screen.fill("#tts-speed", "0.9")
        screen.choose("tts-seed-auto", "fixed")
        self.assertIn("5件変更中", screen.text(".detail-head"))
        screen.view("tts", "simple")
        self.assertIn("詳細設定を5件変更中", screen.text(".hidden-settings"))
        expected = self.settings_shown(".job-form")
        screen.act("submit-tts")
        screen.see("読み上げ「おはようございます。」", ".results")
        [job] = screen.state["jobs"]
        self.assertEqual({line["label"]: line["text"] for line in job["settings"]}, expected)
        self.assertEqual(sum(line["changed"] for line in job["settings"]), 5)
        self.assertIn("この依頼の設定（詳細の変更 5件）", screen.text(".results"))
        self.assertIn("詳細設定の変更 5件", "".join(e["message"] for e in screen.logs))

        # 確認用のボタンから、変えた項目へ移れる
        screen.act("open-detail-tts")
        page.wait("document.activeElement.name === 'tts-voice_source'")
        screen.act("reset-tts-speed")
        page.wait("document.activeElement.id === 'tts-speed'")
        self.assertEqual(self.value("#tts-speed"), "1.00")
        self.assertIn("4件変更中", screen.text(".detail-head"))
        self.assertEqual(self.value("#tts-style_text"), "やわらかく")
        screen.act("reset-all-tts")
        screen.see("すべて初期値", ".detail-head")
        self.assertEqual(self.value("#tts-text"), "おはようございます。")
        self.assertEqual(self.value("#tts-style_text"), "")
        self.assertEqual(self.chosen("tts-voice_source"), "preset")
        # 選んだ録音は消さず、参考音声を選び直すとまた使える
        screen.choose("tts-voice_source", "reference")
        self.assertIn(voice.name, screen.text("#tts-voice_file-row"))

        # ほかのAIの設定は、そのまま残っている
        self.show(FORMS["image_new"])
        self.assertEqual(self.value("#image-steps"), "40")
        self.assertEqual(self.value("#image-prompt"), "夜の港")
        screen.act("reset-all-image")
        screen.see("すべて初期値", ".detail-head")
        self.assertEqual(self.value("#image-prompt"), "夜の港")
        self.assertEqual(self.chosen("image-size"), "square")


class ClickWhileMoving(DetailTest):
    def test_place_is_decided_again(self) -> None:
        """試験の道具は、押す場所を決めた直後に画面が動いたら、決め直してから押す"""
        self.show(FORMS["image_new"], "detail")
        self.screen.page.evaluate(
            "addEventListener('scroll', () => setTimeout(() => { scrollTo(0, 0); window.moved = true; }), { once: true })"
        )
        self.screen.choose("image-size", "portrait")
        self.assertTrue(self.screen.page.evaluate("window.moved"), "画面が動く状況になっていません")


class T11Sending(DetailTest):
    def test_both_views_send_the_same(self) -> None:
        """T11：5つの用途とも、同じ条件なら、簡易と詳細のどちらから実行しても同じ値を送る"""
        screen, page = self.screen, self.screen.page
        picture = self.make_file("元の写真.png", "images/portrait_1.png")
        sound = self.make_file("練習の録音.wav", "audio/voice_low.wav")
        boxes = {
            "chat": "#chat-message",
            "tts": "#tts-text",
            "image_new": "#image-prompt",
            "image_edit": "#image-instruction",
            "music": "#music-description",
        }
        for form in FORMS.values():
            with self.subTest(form=form.id):
                screen.ready(form.service)
                sent = []
                for view in ("simple", "detail"):
                    self.show(form, view)
                    if form.id in boxes:
                        screen.fill(boxes[form.id], "同じ内容の文章")
                    if form.id == "image_edit":
                        page.set_files("#image-source", [picture])
                    if form.id == "score":
                        page.set_files("#score-source", [sound])
                    count = len(screen.sent("jobs/submit"))
                    screen.act(f"submit-{form.service}")
                    self.wait_sent(count + 1)
                    screen.finish_jobs()
                    sent.append(self.last_params)
                self.assertEqual(sent[0], sent[1])
                # 送った値だけで、サーバー側の標準の値とも一致する
                old = {f.key for f in form.fields if not f.advanced}
                short = {key: value for key, value in sent[0].items() if key in old}
                self.assertEqual(
                    parse_job(form.service, sent[0]).params, parse_job(form.service, short).params
                )

    def wait_sent(self, count: int) -> None:
        self.screen.page.wait(
            f"fetch('api/state').then((r) => r.json()).then((s) => !s.reservation)",
        )
        for _ in range(100):
            if len(self.screen.sent("jobs/submit")) >= count:
                self.screen.page.wait("!document.querySelector('.job-form .spin, .composer .spin')")
                return
            self.screen.page.evaluate("new Promise((resolve) => setTimeout(resolve, 20))")
        self.fail("依頼が送られていません")

    def test_accepted_jobs_never_change(self) -> None:
        """T11：処理中と待機中の依頼は、あとから設定を変えたり戻したりしても、受け付けた値のまま"""
        screen = self.screen
        screen.tools()
        screen.prepare("T11")
        self.show(FORMS["image_new"], "detail")
        screen.type("#image-prompt", "雪の街")
        for steps in ("30", "45"):
            screen.fill("#image-steps", steps)
            screen.act("submit-image")
            screen.see(f"{'処理中' if steps == '30' else '待ち'}", ".results")
        screen.fill("#image-steps", "60")
        screen.choose("image-size", "portrait")
        self.check_jobs({"処理中": "30回", "待ち": "45回"})
        screen.act("reset-all-image")
        self.check_jobs({"処理中": "30回", "待ち": "45回"})
        screen.finish_jobs()
        screen.page.wait("document.querySelectorAll('.results .result-image').length === 2")
        self.assertEqual(self.steps_used(), ["45回", "30回"])
        # 完成した結果にも、それぞれの依頼で使った設定が付いている
        shown = screen.page.evaluate(
            "[...document.querySelectorAll('.results .result-image')].map((card) => {"
            " card.querySelector('details').open = true;"
            " return card.querySelector('.setting-list').innerText; })"
        )
        for text, steps in zip(shown, ("45回", "30回"), strict=True):
            self.assertRegex(text, rf"生成ステップ数\s+{steps}")

    def steps_used(self) -> list[str]:
        lines = (
            {line["key"]: line["text"] for line in job["settings"]} for job in self.screen.state["jobs"]
        )
        return [line["steps"] for line in lines]

    def check_jobs(self, expected: dict[str, str]) -> None:
        cards = self.screen.page.evaluate(
            "[...document.querySelectorAll('.result-job')].map((card) => {"
            " card.querySelector('details').open = true;"
            " return [card.querySelector('.badge').innerText.trim(), card.querySelector('.setting-list').innerText]; })"
        )
        self.assertEqual({state for state, _ in cards}, set(expected))
        for state, text in cards:
            self.assertRegex(text, rf"生成ステップ数\s+{expected[state]}")
            self.assertIn("横長（1216 × 832）", text)

    def test_formats_without_a_sample(self) -> None:
        """T11：見本のない出力形式では、選択の確認だけで終わり、譜面も保存ボタンも出さない"""
        screen, page = self.screen, self.screen.page
        screen.ready("score")
        self.show(FORMS["score"], "detail")
        page.set_files("#score-source", [self.make_file("練習の録音.wav", "audio/voice_low.wav")])
        screen.choose("score-content", "melody")
        screen.choose("score-output", "midi")
        screen.act("submit-score")
        screen.see("採譜「練習の録音.wav」", ".results")
        screen.finish_jobs()
        screen.see("「MIDI」は、選択の確認だけで終わりました。", ".results")
        self.assertIn("デモ結果", screen.text(".results"))
        self.assertIn("この依頼の設定（詳細の変更 2件）", screen.text(".results"))
        self.assertFalse(screen.exists(".results button, .results .result-score"))
        self.assertEqual([f for f in screen.state["files"] if f["kind"] == "output"], [])

    def test_chat_keeps_the_settings(self) -> None:
        """T11：会話は送信後に本文と添付だけを空にし、詳細設定は次のメッセージにも使う"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"], "detail")
        screen.fill("#chat-temperature", "0.2")
        screen.fill("#chat-top_k", "0")
        photo = self.make_file("質問の画像.png", "images/landscape_2.png")
        page.set_files("#chat-images", [photo])
        screen.type("#chat-message", "一つ目の質問")
        page.press("Enter", ctrl=True)
        page.wait("document.querySelector('#chat-message').value === ''")
        screen.gone(".attachments")
        self.assertEqual(self.last_params["images"][0]["name"], photo.name)
        self.assertEqual(self.value("#chat-temperature"), "0.2")
        self.assertIn("2件変更中", screen.text(".detail-head"))
        screen.finish_jobs()
        screen.view("chat", "simple")
        self.assertIn("詳細設定を2件変更中", screen.text(".hidden-settings"))
        screen.type("#chat-message", "二つ目の質問")
        screen.act("submit-chat")
        page.wait("document.querySelector('#chat-message').value === ''")
        second = self.last_params
        self.assertEqual(second["images"], [])
        self.assertEqual((second["temperature"], second["top_k"]), (0.2, 0))
        screen.finish_jobs()
        screen.see("この返答の設定（詳細の変更 2件）", ".messages")

    def test_text_written_while_sending_is_kept(self) -> None:
        """T11：送信の応答を待つ間に書いた次の文章は、送り終えても消さない"""
        screen, page = self.screen, self.screen.page
        screen.ready("chat")
        self.show(FORMS["chat"], "simple")
        # 応答の遅い状態を作る。送る内容には手を加えない
        page.evaluate(
            "const real = window.fetch;"
            " window.fetch = async (url, options) => {"
            " if (String(url).includes('jobs/submit')) await new Promise((go) => { window.go = go; });"
            " return real(url, options); }; null"
        )
        screen.type("#chat-message", "はじめの質問")
        screen.act("submit-chat")
        page.wait("typeof window.go === 'function'")
        screen.fill("#chat-message", "次に聞きたいこと")
        page.evaluate("go(); null")
        screen.see("はじめの質問", ".messages")
        page.wait("!document.querySelector('.composer .spin')")
        self.assertEqual(self.last_params["message"], "はじめの質問")
        self.assertEqual(self.value("#chat-message"), "次に聞きたいこと")


# --- T12：誤った値は送らず、どう直すかを日本語で示す ---------------------------


# 数値の欄に入れてみる内容。範囲や刻みに合うかは、項目によって変わる
ODD_NUMBERS = [
    "", "　", "abc", "一", "0", "-0", "-1", "+1", "1", "1.0", "0.05", ".5", "5.", "1.03", "0.1.2",
    "1e3", "３２", "１．５", "−１", "1,024", "1,0000", "64", "512", "513", "2048", "2147483647",
    "2147483648", "99999999999999999999", "0x10", "true", "NaN",
]  # fmt: skip

_READ_FORMS = """
(async (cases) => {
  const forms = await import('/js/forms.js');
  return cases.map(([formId, mode, values]) => {
    if (mode) forms.setValue(formId, 'mode', mode);
    forms.clearSent(formId, forms.readForm(formId));
    forms.resetAdvanced(formId);
    for (const [key, raw] of Object.entries(values)) forms.setValue(formId, key, raw);
    const read = forms.readForm(formId);
    return {
      errors: read.errors.map((item) => [item.spec.key, item.error]),
      changed: read.changed.map((item) => item.spec.key),
      lines: forms.linesOf(read).map((line) => [line.key, line.label, line.text, line.changed]),
      params: read.errors.length ? null : forms.paramsOf(read),
      raw: read.list.filter((item) => item.used).map((item) => [item.spec.key, item.raw]),
    };
  });
})(%s)
"""


def unchecked(f: Field, raw: Any) -> Any:
    """入力欄の内容を、確かめずにそのまま送ったときの値。"""
    if isinstance(f, FileField):
        files = raw if isinstance(raw, list) else [raw]
        bare = [{"name": file["name"], "size": file["size"]} for file in files]
        return bare if isinstance(raw, list) else bare[0]
    if not isinstance(f, NumberField) or raw is None:
        return raw
    text = unicodedata.normalize("NFKC", raw).replace("−", "-").strip()
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    if not text:
        return None
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", text):
        return raw
    number = float(text)
    return int(number) if number.is_integer() else number


class T12Checks(DetailTest):
    def test_screen_and_server_agree(self) -> None:
        """T12：範囲外・空欄・ゼロ・不正な型などの1,500通りで、画面とサーバーの判定・文面・表示が一致する"""
        pick = random.Random(20261225)
        cases: list[tuple[str, str | None, dict[str, Any]]] = []
        for form in FORMS.values():
            mode = form.id.removeprefix("image_") if form.service == "image" else None
            for _ in range(250):
                cases.append((form.id, mode, self.make_values(pick, form)))
        results = self.screen.page.evaluate(_READ_FORMS % json.dumps(cases, ensure_ascii=False))
        accepted = refused = 0
        for (form_id, _, values), result in zip(cases, results, strict=True):
            form = FORMS[form_id]
            with self.subTest(form=form_id, values=str(values)[:300]):
                if result["errors"]:
                    refused += 1
                    raw = {key: value for key, value in result["raw"] if not self.is_blank(form, key, value)}
                    blank = {key for key, _ in result["raw"] if key not in raw}
                    # 「指定する」を選んで空欄のままにした誤りは、画面にしか分からない。残りをサーバーと比べる
                    left = [error for error in result["errors"] if error[0] not in blank]
                    self.assertEqual({key for key, _ in result["errors"]} & blank, blank)
                    if not left:
                        continue
                    params = {
                        key: unchecked(form.find(key), value)
                        for key, value in raw.items()
                        if value is not None or isinstance(form.find(key), NumberField)
                    }
                    with self.assertRaises(InvalidInput) as error:
                        parse_job(form.service, params)
                    self.assertIn([error.exception.field, str(error.exception)], left)
                else:
                    accepted += 1
                    lines = parse_job(form.service, result["params"]).settings
                    self.assertEqual(
                        [[s.key, s.label, s.text, s.changed] for s in lines], result["lines"]
                    )
                    self.assertEqual([s.key for s in lines if s.changed], result["changed"])
        # 片方だけに偏った試験になっていない
        self.assertGreater(accepted, 200)
        self.assertGreater(refused, 200)

    @staticmethod
    def is_blank(form: Form, key: str, raw: Any) -> bool:
        f = form.find(key)
        return isinstance(f, NumberField) and bool(f.auto) and isinstance(raw, str) and not raw.strip()

    @staticmethod
    def make_values(pick: random.Random, form: Form) -> dict[str, Any]:
        """いくつかの項目を、正しいものと誤ったものを混ぜて変える。"""
        values: dict[str, Any] = {}
        file = {"name": "録音（その１）.wav", "size": 1234, "url": "blob:なし"}
        for f in form.fields:
            if f.key == "mode":
                continue
            if isinstance(f, TextField):
                long = "長" * f.limit
                usual = f.example if f.required else ""
                values[f.key] = pick.choice([usual, usual, usual, f.example, " \n", "絵文字😀", long, long + "い"])
            elif isinstance(f, FileField):
                usual = file if f.many == 1 else pick.choice([[], [file], [file] * f.many])
                values[f.key] = usual if f.many > 1 or pick.random() < 0.85 else None
            elif pick.random() < 0.35:
                if isinstance(f, ChoiceField):
                    values[f.key] = pick.choice(f.choices).value
                elif isinstance(f, NumberField):
                    edges = [f.low, f.high, f.low - f.step, f.high + f.step, f.low + f.step]
                    texts = [f"{edge:.{f.digits}f}" for edge in edges]
                    values[f.key] = pick.choice([None] * bool(f.auto) + texts * 3 + ODD_NUMBERS)
        return values

    def test_wrong_values_stop_before_sending(self) -> None:
        """T12：誤った数値は欄のすぐ下に理由と直し方が出て、直すまで送信されない"""
        screen, page = self.screen, self.screen.page
        screen.tools()
        screen.prepare("T12")
        self.show(FORMS["tts"], "detail")
        screen.type("#tts-text", "おはようございます。")
        for text, cause in (
            ("0.2", "「読み上げ速度」は0.25〜4の範囲で指定します（いまの値：0.2）。範囲内の数値に直してください。"),
            ("4.05", "「読み上げ速度」は0.25〜4の範囲で指定します（いまの値：4.05）。範囲内の数値に直してください。"),
            ("1.03", "「読み上げ速度」は0.05刻みで指定します（いまの値：1.03）。たとえば1か1.05にしてください。"),
            ("", "「読み上げ速度」が空です。0.25〜4の数値を入力するか、初期値に戻してください。"),
            ("速く", "「読み上げ速度」を数値として読み取れません。半角の数字で入力してください。"),
        ):
            with self.subTest(value=text):
                screen.fill("#tts-speed", text)
                screen.see(cause, "#tts-speed-row .field-message")
                self.assertEqual(page.evaluate("document.querySelector('#tts-speed').ariaInvalid"), "true")
                self.assertIn(cause, page.spoken("#tts-speed")[0]["description"])
                screen.act("submit-tts")
                screen.see("まだ実行していません。1件を直してください", ".problems")
                page.wait("document.activeElement.id === 'tts-speed'")
        screen.fill("#tts-speed", "1")
        screen.gone(".problems")
        self.assertIn("すべて初期値", screen.text(".detail-head"))
        # 直し終えたあとは、書いている途中では何も言わず、入力を終えてから知らせる
        screen.click("#tts-speed")
        page.press("a", ctrl=True)
        page.insert_text("9")
        page.wait("document.querySelector('.detail-head').innerText.includes('1件変更中')")
        self.assertFalse(screen.exists("#tts-speed-row .field-message") or screen.exists(".problems"))
        page.press("Tab")
        screen.see("（いまの値：9）", "#tts-speed-row .field-message")
        self.assertFalse(screen.exists(".problems"))
        self.assertEqual(screen.sent("jobs/submit"), [])
        for text, sent in (("0.25", 0.25), ("4", 4)):
            screen.fill("#tts-speed", text)
            screen.gone(".problems")
            self.assertFalse(screen.exists("#tts-speed-row .field-message"))
            count = len(screen.sent("jobs/submit"))
            screen.act("submit-tts")
            page.wait(f"document.querySelectorAll('.results .result').length > {count}")
            self.assertEqual(self.last_params["speed"], sent)

    def test_step_buttons(self) -> None:
        """T12：「−」「＋」と矢印キーは、きりのよい値へ動き、範囲の端で止まる"""
        screen, page = self.screen, self.screen.page
        self.show(FORMS["image_new"], "detail")
        more, less = "大きく", "小さく"

        def press(label: str, way: str) -> None:
            screen.click(f'[aria-label="「{label}」を{way}する"]')

        for key, label, start, moves in (
            ("steps", "生成ステップ数", "27", [(more, "30"), (more, "35"), (less, "30"), (less, "25")]),
            ("steps", "生成ステップ数", "57", [(more, "60"), (more, "60"), (less, "55")]),
            ("steps", "生成ステップ数", "3", [(less, "1"), (less, "1"), (more, "5")]),
            ("cfg", "指示の反映の強さ（CFG）", "1.2", [(more, "1.5"), (more, "2.0"), (less, "1.5")]),
            ("width", "出力の幅", "1216", [(more, "1280"), (less, "1216")]),
            ("width", "出力の幅", "2048", [(more, "2048"), (less, "1984")]),
        ):
            with self.subTest(item=label, start=start):
                screen.fill(f"#image-{key}", start)
                for way, expected in moves:
                    press(label, way)
                    page.wait(f"document.querySelector('#image-{key}').value === '{expected}'")
                self.assertFalse(screen.exists(f"#image-{key}-row .field-message"))
        # 矢印キーは、1刻みずつ
        screen.fill("#image-cfg", "4.9")
        screen.click("#image-cfg")
        for arrow, expected in (("ArrowUp", "5.0"), ("ArrowUp", "5.0"), ("ArrowDown", "4.9")):
            page.press(arrow)
            page.wait(f"document.querySelector('#image-cfg').value === '{expected}'")

    def test_hidden_mistake_leads_to_the_item(self) -> None:
        """T12：詳細に隠れた誤りは、簡易でも件数と理由を示し、実行しようとするとその欄へ案内する"""
        screen, page = self.screen, self.screen.page
        screen.ready("tts")
        self.show(FORMS["tts"], "detail")
        screen.type("#tts-text", "おはようございます。")
        screen.choose("tts-voice_source", "caption")
        screen.fill("#tts-steps", "3")
        screen.view("tts", "simple")
        notice = screen.text(".hidden-settings")
        self.assertIn("詳細設定に、直す項目が2件あります", notice)
        self.assertIn("「声質の説明」が空です。", notice)
        screen.act("submit-tts")
        page.wait("document.activeElement.id === 'tts-voice_text'")
        self.assertEqual(self.chosen("tts-view"), "detail")
        problems = screen.text(".problems")
        self.assertIn("2件を直してください", problems)
        self.assertIn("「音声の生成ステップ数」は4〜100の範囲で指定します（いまの値：3）。", problems)
        screen.button("「音声の生成ステップ数」へ移動")
        page.wait("document.activeElement.id === 'tts-steps'")
        self.assertEqual(screen.sent("jobs/submit"), [])
        # 誤りのある方式をやめれば、その項目は送信も検証もしない
        screen.choose("tts-voice_source", "preset")
        screen.act("reset-tts-steps")
        screen.gone(".problems")

    def test_zero_auto_and_one_voice(self) -> None:
        """T12：ゼロと「自動」を区別し、声質は選んだ方式の値だけを送る"""
        screen, page = self.screen, self.screen.page
        screen.ready("tts")
        self.show(FORMS["tts"], "detail")
        screen.type("#tts-text", "おはようございます。")
        self.assertIn("自動（実行ごとに選ぶ）", screen.text("#tts-seed-row"))
        self.send_and_check(voice="female_calm", voice_source="preset", style="normal", seed=None)
        screen.choose("tts-seed-auto", "fixed")
        screen.fill("#tts-seed", "0")
        self.send_and_check(voice="female_calm", voice_source="preset", style="normal", seed=0)

        screen.choose("tts-voice_source", "caption")
        screen.type("#tts-voice_text", "低めの声")
        self.assertIn("ここの候補は使いません", screen.text("#tts-voice-row"))
        self.send_and_check(voice_source="caption", voice_text="低めの声", style="normal", seed=0)

        screen.choose("tts-voice_source", "reference")
        voice = self.make_file("参考の声.wav", "audio/voice_low.wav")
        page.set_files("#tts-voice_file", [voice])
        screen.type("#tts-style_text", "ゆっくり")
        self.assertIn("ここの候補は使いません", screen.text("#tts-style-row"))
        described = {"name": voice.name, "size": voice.stat().st_size}
        self.send_and_check(voice_source="reference", voice_file=described, style_text="ゆっくり", seed=0)

        # 前の方式の値は、消えずに残っていて、混ざらない
        screen.choose("tts-voice_source", "caption")
        self.assertEqual(self.value("#tts-voice_text"), "低めの声")
        screen.choose("tts-seed-auto", "auto")
        self.send_and_check(voice_source="caption", voice_text="低めの声", style_text="ゆっくり", seed=None)
        screen.choose("tts-seed-auto", "fixed")
        self.assertEqual(self.value("#tts-seed"), "0")

    def send_and_check(self, **expected: Any) -> None:
        """実行し、共通の値のほかに、期待した項目だけを送ったことを確かめる。"""
        count = len(self.screen.sent("jobs/submit"))
        self.screen.act("submit-tts")
        self.screen.page.wait(
            f"fetch('api/state').then((r) => r.json()).then((s) => s.jobs.length === {count + 1})"
        )
        common = {"text": "おはようございます。", "style_text": "", "speed": 1, "steps": 40}
        self.assertEqual(self.last_params, {**common, **expected})

    def test_server_refuses_what_the_screen_missed(self) -> None:
        """T12：画面の確認をすり抜けた値も、サーバーが理由を付けて断り、直す欄へ案内する"""
        screen, page = self.screen, self.screen.page
        screen.ready("tts")
        self.show(FORMS["tts"], "simple")
        screen.type("#tts-text", "おはようございます。")
        # 送る直前に内容を書き換えて、画面とサーバーの食い違いを作る
        page.evaluate(
            "(() => { const real = window.fetch; window.fetch = (path, options) => {"
            " if (path !== 'api/jobs/submit') return real(path, options);"
            " const body = JSON.parse(options.body); Object.assign(body.params, window.tampered);"
            " return real(path, { ...options, body: JSON.stringify(body) }); }; return null; })()"
        )
        for tampered, reason, place in (
            ({"speed": 9}, "「読み上げ速度」は0.25〜4の範囲で指定します（いまの値：9）。", "tts-speed"),
            ({"speed": "1"}, "「読み上げ速度」を数値として読み取れません。", "tts-speed"),
            ({"steps": None}, "「音声の生成ステップ数」が空です。", "tts-steps"),
            ({"seed": True}, "「乱数シード」を数値として読み取れません。", "tts-seed-auto"),
            ({"voice_text": "低めの声"}, "「声質の説明」は、いまの選択では使いません。", None),
            ({"style_text": "静かに"}, "「話し方」と「話し方の説明」は、同時に使えません。", "tts-style"),
            ({"command": "dir"}, "対応していない入力項目が含まれています。", None),
        ):
            with self.subTest(tampered=tampered):
                screen.view("tts", "simple")
                page.evaluate(f"window.tampered = {json.dumps(tampered)}; null")
                screen.act("submit-tts")
                screen.see(reason, ".problems")
                self.assertIn("受け付けられませんでした", screen.text(".problems"))
                if place:
                    page.wait(f"[document.activeElement.id, document.activeElement.name].includes('{place}')")
                    self.assertIn(reason, screen.text(f"#{place.removesuffix('-auto')}-row"))
        self.assertEqual(screen.state["jobs"], [])
        self.assertEqual(self.value("#tts-text"), "おはようございます。")
        # わざと起こした拒否の記録だけは、起きて当然なので除く
        page.events[:] = [e for e in page.events if "status of 400" not in json.dumps(e)]


if __name__ == "__main__":
    unittest.main()
