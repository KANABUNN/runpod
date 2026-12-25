"""各AIの入力項目の定義と、サーバー側の検証（合格条件 T09・T11・T12 の内部）。"""

import json
import math
import re
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any

import runpod_manager
from runpod_manager.core.fields import ChoiceField, Field, FileField, Form, NumberField, TextField
from runpod_manager.core.forms import FORMS, InvalidInput, parse_job
from runpod_manager.demo.tools import SCENARIOS
from tests.support import JOBS, Demo

JAPANESE = re.compile("[ぁ-んァ-ヶ一-龠]")
FILE = {"name": "録音（その１）.wav", "size": 1234}

# 省くと標準の値になる項目を除いた、最小限の依頼
SMALLEST: dict[str, dict[str, Any]] = {
    "chat": {"message": "こんにちは"},
    "tts": {"text": "おはようございます。", "voice": "narrator", "style": "normal"},
    "image_new": {"mode": "new", "prompt": "夕焼けの海", "size": "square"},
    "image_edit": {"mode": "edit", "prompt": "空を青く", "source": FILE},
    "music": {"description": "明るい曲"},
    "score": {"source": FILE},
}


def numbers() -> list[tuple[Form, NumberField]]:
    return [(form, f) for form in FORMS.values() for f in form.fields if isinstance(f, NumberField)]


def enabling(f: Field) -> dict[str, Any]:
    """その項目を使う状態にするための、ほかの項目の選択。"""
    return {} if f.when is None else {f.when.key: f.when.value}


def request(form: Form, **changes: Any) -> dict[str, Any]:
    """最小限の依頼に変更を加える。変更によって使わなくなる候補は除く。"""
    params = dict(SMALLEST[form.id])
    if form.id == "tts":
        if changes.get("voice_source", "preset") != "preset":
            del params["voice"]
        if str(changes.get("style_text", "")).strip():
            del params["style"]
    return {**params, **changes}


def refusal(form: Form, params: dict[str, Any]) -> InvalidInput:
    try:
        parse_job(form.service, params)
    except InvalidInput as error:
        return error
    raise AssertionError(f"受け付けられました：{params}")


class Definitions(unittest.TestCase):
    def each(self) -> list[tuple[Form, Field]]:
        return [(form, f) for form in FORMS.values() for f in form.fields]

    def test_every_field_is_explained_in_japanese(self) -> None:
        """T09：全項目に、日本語の名前・短い説明・詳しい説明と、詳細の項目には元の名前と根拠がある"""
        for form, f in self.each():
            with self.subTest(form=form.id, field=f.key):
                for text in (f.label, f.summary, f.detail):
                    self.assertRegex(text, JAPANESE)
                self.assertTrue(f.summary.endswith("。") and f.detail.endswith("。"))
                # 名前だけの繰り返しではない、短い説明になっている
                self.assertGreaterEqual(len(f.summary), 12)
                self.assertLessEqual(len(f.summary), 90)
                if f.advanced:
                    self.assertTrue(f.original, "実機で渡す先の名前がありません")
                    self.assertRegex(f.basis, "試作版の設定|による。|（2026年12月確認）")

    def test_numbers_have_unit_range_and_trend(self) -> None:
        """T09：数値には、範囲・刻み・初期値か自動・増減の傾向があり、互いに矛盾しない"""
        for form, f in numbers():
            with self.subTest(form=form.id, field=f.key):
                self.assertLess(f.low, f.high)
                step = Decimal(str(f.step))
                self.assertEqual((Decimal(str(f.high)) - Decimal(str(f.low))) % step, 0)
                self.assertEqual(Decimal(str(f.nudge or f.step)) % step, 0)
                self.assertTrue(f.trend or (f.up and f.down))
                starts = [f.default, f.start, *f.follow_values.values()]
                for value in starts:
                    if value is not None:
                        f.check(value)
                # 初期値は、数値・自動・ほかの項目に合わせる、のどれか一つ
                self.assertEqual(sum((f.default is not None, bool(f.auto), f.follows is not None)), 1)
                self.assertEqual(bool(f.auto), f.start is not None)

    def test_choices_say_when_to_use_them(self) -> None:
        """T09：選択肢には、違いと使う場面の説明があり、値と名前が重ならない"""
        for form, f in self.each():
            if not isinstance(f, ChoiceField):
                continue
            with self.subTest(form=form.id, field=f.key):
                self.assertEqual(len({c.value for c in f.choices}), len(f.choices))
                self.assertEqual(len({c.label for c in f.choices}), len(f.choices))
                for choice in f.choices:
                    self.assertRegex(choice.note, JAPANESE)
                if f.default is not None:
                    self.assertIn(f.default, {c.value for c in f.choices})

    def test_text_has_an_example(self) -> None:
        """T09：文章の項目には、上限に収まる入力例がある"""
        for form, f in self.each():
            if isinstance(f, TextField):
                with self.subTest(form=form.id, field=f.key):
                    self.assertRegex(f.example, JAPANESE)
                    self.assertLessEqual(len(f.example), min(60, f.limit))

    def test_conditions_point_to_real_items(self) -> None:
        """条件に使う項目と選択肢が、同じ用途の中に実際にある"""
        for form, f in self.each():
            with self.subTest(form=form.id, field=f.key):
                if f.when is not None:
                    source = form.find(f.when.key)
                    assert isinstance(source, ChoiceField)
                    self.assertIn(f.when.value, {c.value for c in source.choices})
                if f.yields_to is not None:
                    self.assertIsInstance(form.find(f.yields_to), TextField)

    def test_definitions_reach_the_screen(self) -> None:
        """画面へ渡す定義は、サーバーの検証に使うものと同じで、そのままJSONにできる"""
        meta = json.loads(json.dumps(Demo().api.meta(), allow_nan=False))
        self.assertEqual(list(meta["forms"]), list(FORMS))
        for form in FORMS.values():
            shown = meta["forms"][form.id]["fields"]
            self.assertEqual([f["key"] for f in shown], [f.key for f in form.fields])
            self.assertEqual([f["label"] for f in shown], [f.label for f in form.fields])

    def test_guide_covers_every_condition(self) -> None:
        """試験ツールの「試験手順」に、T01〜T15がそろっている"""
        guide = Path(runpod_manager.__file__).parent / "static/js/panels/guide.js"
        ids = re.findall(r"^    id: '(T\d\d)',$", guide.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertEqual(tuple(ids), SCENARIOS)
        demo = Demo()
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                self.assertIn(scenario, demo.run("demo/scenario", scenario=scenario)["message"])


class Numbers(unittest.TestCase):
    def params(self, form: Form, f: NumberField, value: Any) -> dict[str, Any]:
        return request(form, **enabling(f), **{f.key: value})

    def test_limits(self) -> None:
        """T12：全数値項目で、上限と下限ちょうどは受け付け、1刻みでも外れると理由を付けて断る"""
        for form, f in numbers():
            low, high, step = (Decimal(str(n)) for n in (f.low, f.high, f.step))
            for value in (low, high):
                with self.subTest(form=form.id, field=f.key, value=value):
                    sent = float(value) if f.digits else int(value)
                    self.assertEqual(parse_job(form.service, self.params(form, f, sent)).params[f.key], sent)
            for value in (low - step, high + step, -high, high * 1000):
                with self.subTest(form=form.id, field=f.key, value=value):
                    sent = float(value) if f.digits else int(value)
                    error = refusal(form, self.params(form, f, sent))
                    self.assertEqual(error.field, f.key)
                    self.assertIn(f"「{f.label}」は{f.range_text}の範囲で指定します", str(error))
                    self.assertIn("範囲内の数値に直してください。", str(error))

    def test_between_steps(self) -> None:
        """T12：刻みに合わない値は、使える値の例を添えて断る"""
        for form, f in numbers():
            with self.subTest(form=form.id, field=f.key):
                between = float(Decimal(str(f.low)) + Decimal(str(f.step)) / 2)
                error = refusal(form, self.params(form, f, between))
                self.assertEqual(error.field, f.key)
                self.assertIn(f.step_text, str(error))
                [example] = re.findall(r"たとえば([\d.,]+)か", str(error))
                parse_job(form.service, self.params(form, f, float(example.replace(",", ""))))

    def test_wrong_types(self) -> None:
        """T12：文字・真偽値・配列・無限大などを、数値として受け付けない"""
        for form, f in numbers():
            for value in ("1", "", True, False, [], {}, math.nan, math.inf, -math.inf):
                with self.subTest(form=form.id, field=f.key, value=value):
                    error = refusal(form, self.params(form, f, value))
                    self.assertEqual(error.field, f.key)
                    self.assertIn(f"「{f.label}」を数値として読み取れません。", str(error))

    def test_empty_automatic_and_zero_are_different(self) -> None:
        """T12：空（null）は「自動」のある項目だけで使え、ゼロとは別の値になる"""
        for form, f in numbers():
            with self.subTest(form=form.id, field=f.key):
                if f.auto:
                    job = parse_job(form.service, self.params(form, f, None))
                    self.assertIsNone(job.params[f.key])
                    [line] = [s for s in job.settings if s.key == f.key]
                    self.assertEqual((line.text, line.changed), (f"自動（{f.auto}）", False))
                else:
                    error = refusal(form, self.params(form, f, None))
                    self.assertIn(f"「{f.label}」が空です。", str(error))
        zero = parse_job("tts", request(FORMS["tts"], seed=0))
        [line] = [s for s in zero.settings if s.key == "seed"]
        self.assertEqual((zero.params["seed"], line.text, line.changed), (0, "0", True))
        chat = parse_job("chat", request(FORMS["chat"], top_k=0, temperature=0))
        self.assertEqual((chat.params["top_k"], chat.params["temperature"]), (0, 0))

    def test_decimals_are_exact(self) -> None:
        """0.1や0.05の刻みで、計算の誤差による取りこぼしがない"""
        for form, f in numbers():
            if not f.digits:
                continue
            step, value = Decimal(str(f.step)), Decimal(str(f.low))
            while value <= Decimal(str(f.high)):
                self.assertEqual(f.check(float(value)), float(value))
                value += step


class Requests(unittest.TestCase):
    def test_unknown_items_are_refused(self) -> None:
        """T12：5つの用途のどれも、決めていない項目を受け付けない"""
        for form in FORMS.values():
            for key in ("command", "min_p", "Steps", "__proto__", ""):
                with self.subTest(form=form.id, key=key):
                    error = refusal(form, request(form, **{key: 1}))
                    self.assertEqual(str(error), "対応していない入力項目が含まれています。")
        # 別の用途や、もう一方の作り方の項目も混ぜられない
        refusal(FORMS["image_new"], request(FORMS["image_new"], source=FILE))
        refusal(FORMS["chat"], request(FORMS["chat"], steps=10))

    def test_only_one_way_to_choose_the_voice(self) -> None:
        """T12：声質は一つの方式だけ。選んでいない方式の値と、話し方の二重の指定は断る"""
        form, base = FORMS["tts"], {"text": "おはようございます。"}
        ways = {
            "preset": {"voice": "narrator"},
            "caption": {"voice_text": "低めの声"},
            "reference": {"voice_file": FILE},
        }
        for way, own in ways.items():
            with self.subTest(way=way):
                parse_job("tts", {**base, "style": "normal", "voice_source": way, **own})
                error = refusal(form, {**base, "style": "normal", "voice_source": way})
                self.assertEqual(error.field, next(iter(own)))
            for other, extra in ways.items():
                if other != way:
                    with self.subTest(way=way, extra=other):
                        mixed = {**base, "style": "normal", "voice_source": way, **own, **extra}
                        error = refusal(form, mixed)
                        self.assertEqual(error.field, next(iter(extra)))
                        self.assertIn("いまの選択では使いません", str(error))
        both = {**base, "voice": "narrator", "style": "happy", "style_text": "静かに"}
        self.assertIn("同時に使えません", str(refusal(form, both)))
        del both["style"]
        self.assertEqual(parse_job("tts", both).params["style_text"], "静かに")

    def test_text_rules(self) -> None:
        """T12：空白だけの本文と、上限を1文字でも超えた文章は、直し方を付けて断る"""
        for form in FORMS.values():
            for f in form.fields:
                if not isinstance(f, TextField):
                    continue
                chosen = enabling(f)
                parse_job(form.service, request(form, **chosen, **{f.key: "😀" * f.limit}))
                error = refusal(form, request(form, **chosen, **{f.key: "あ" * (f.limit + 1)}))
                self.assertIn(f"いまは{f.limit + 1:,}文字", str(error))
                self.assertIn(f"{f.limit:,}文字以内に短くしてください。", str(error))
                blank = request(form, **chosen, **{f.key: " 　\n"})
                if f.required:
                    self.assertIn(f"「{f.label}」が空です。", str(refusal(form, blank)))
                else:
                    self.assertEqual(parse_job(form.service, blank).params[f.key], "")
                self.assertEqual(refusal(form, request(form, **chosen, **{f.key: 1})).field, f.key)

    def test_files_are_names_and_sizes_only(self) -> None:
        """ファイルは名前とサイズだけ。中身や場所を含む送信は断る"""
        for form in FORMS.values():
            for f in form.fields:
                if not isinstance(f, FileField):
                    continue
                for value in (
                    {**FILE, "data": "UklGRg=="},
                    {"name": "C:\\音声\\録音.wav", "size": 1},
                    {"name": "録音.wav", "size": -1},
                    {"name": "録音.wav", "size": "1"},
                    {"name": " ", "size": 1},
                    "録音.wav",
                ):
                    with self.subTest(form=form.id, field=f.key, value=str(value)):
                        sent = value if f.many == 1 else [value]
                        error = refusal(form, request(form, **enabling(f), **{f.key: sent}))
                        self.assertEqual(error.field, f.key)

    def test_number_of_pictures(self) -> None:
        """T12：会話の添付は0〜4枚。画像だけでも送れるが、文章も画像もなければ断る"""
        form = FORMS["chat"]
        for count in (0, 4):
            self.assertEqual(len(parse_job("chat", request(form, images=[FILE] * count)).params["images"]), count)
        error = refusal(form, request(form, images=[FILE] * 5))
        self.assertEqual(error.field, "images")
        self.assertIn("4枚までにしてください。", str(error))
        parse_job("chat", {"images": [FILE]})
        self.assertIn("「メッセージ」が空です。", str(refusal(form, {"message": "", "images": []})))

    def test_first_edition_requests_still_work(self) -> None:
        """T11：第1回の形式の依頼も受け付け、詳細の項目には標準の値を補う"""
        for service, params in JOBS.items():
            with self.subTest(service=service):
                job = parse_job(service, params)
                form = FORMS[f"image_{params['mode']}" if service == "image" else service]
                self.assertEqual(set(job.params), {f.key for f in form.fields})
                self.assertFalse([line for line in job.settings if line.changed])
        image = parse_job("image", JOBS["image"]).params
        self.assertEqual((image["width"], image["height"], image["steps"], image["cfg"]), (1024, 1024, 25, 1.0))

    def test_image_size(self) -> None:
        """T11：幅と高さは「画像の形」に合わせて決まり、別に指定すると「カスタム」になる"""
        form = FORMS["image_new"]

        def size_of(**changes: Any) -> tuple[str, int]:
            job = parse_job("image", request(form, **changes))
            changed = sum(line.changed for line in job.settings)
            return next(line.text for line in job.settings if line.key == "size"), changed

        self.assertEqual(size_of(size="landscape"), ("横長（1216 × 832）", 0))
        self.assertEqual(size_of(size="landscape", width=1024), ("カスタム（1024 × 832）", 1))
        # 別の候補と同じ大きさなら、その候補を選んだのと同じに扱う
        self.assertEqual(size_of(size="landscape", width=832, height=1216), ("縦長（832 × 1216）", 0))


class Settings(unittest.TestCase):
    def test_settings_are_fixed_when_accepted(self) -> None:
        """T11：受け付けた依頼の設定は、待機中・処理中・完了後のどの時点でも変わらない"""
        demo = Demo()
        demo.start("image")
        demo.run("demo/hold", target="jobs", held=True)
        base = JOBS["image"]
        params = {**base, "steps": 30}
        first = demo.submit("image", **params)
        params["steps"] = 45  # 送ったあとの書き換えは、届いた依頼に影響しない
        second = demo.submit("image", **params)

        def steps() -> dict[str, str]:
            lines = {j["id"]: j["settings"] for j in demo.state["jobs"]}
            return {key: next(s["text"] for s in value if s["key"] == "steps") for key, value in lines.items()}

        expected = {first: "30回", second: "45回"}
        self.assertEqual(steps(), expected)
        demo.run("demo/hold", target="jobs", held=False)
        demo.wait(60)
        self.assertEqual({j["status"] for j in demo.state["jobs"]}, {"done"})
        self.assertEqual(steps(), expected)

    def test_old_results_keep_their_settings(self) -> None:
        """T11：結果が画面に残っている間は、何件前の依頼でも、使った設定を確かめられる"""
        demo = Demo()
        demo.start("image")
        first = demo.submit("image", **{**JOBS["image"], "steps": 30})
        for _ in range(15):
            demo.submit("image")
        demo.wait(600)
        self.assertEqual(demo.files(kind="output")[0]["job"], first)
        [job] = [j for j in demo.state["jobs"] if j["id"] == first]
        self.assertEqual([s["text"] for s in job["settings"] if s["changed"]], ["30回"])

    def test_state_and_logs_have_no_written_text(self) -> None:
        """設定の一覧とログには、文章そのものではなく文字数だけを残す"""
        demo = Demo()
        demo.start("tts")
        words = {"text": "ひみつの本文", "voice_text": "ひみつの声", "style_text": "ひみつの話し方"}
        demo.submit("tts", voice_source="caption", **words)
        demo.wait(20)
        [job] = demo.state["jobs"]
        shown = {s["label"]: s["text"] for s in job["settings"]}
        self.assertEqual((shown["本文"], shown["声質の説明"], shown["話し方の説明"]), ("6文字", "5文字", "7文字"))
        kept = json.dumps([job["settings"], demo.logs], ensure_ascii=False)
        for text in words.values():
            self.assertNotIn(text, kept)
        self.assertIn("詳細設定の変更 3件", kept)

    def test_formats_without_a_sample(self) -> None:
        """見本のない出力形式では、見本を別の形式に見せかけず、ファイルも作らない"""
        for output in ("abc", "midi", "json"):
            with self.subTest(output=output):
                demo = Demo()
                demo.start("score")
                demo.submit("score", source=FILE, output=output)
                demo.wait(20)
                [job] = demo.state["jobs"]
                self.assertEqual(job["status"], "done")
                self.assertTrue(job["note"])
                self.assertEqual(demo.files(kind="output"), [])


if __name__ == "__main__":
    unittest.main()
