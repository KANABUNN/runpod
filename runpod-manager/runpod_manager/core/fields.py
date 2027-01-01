"""入力項目の種類と、値の確かめ方。

項目の説明・範囲・初期値は `forms.py` に1度だけ書き、画面にも同じ定義を渡す。
画面側の確かめ方（static/js/forms.js）は、ここと同じ条件・同じ文面にそろえている。
"""

import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, ClassVar

MAX_FILE_NAME = 255
MAX_FILE_SIZE = 50 * 1024**3
# 先に転送した画像の受付番号
REFERENCE = re.compile(r"[0-9A-Za-z_-]{43}")


class InvalidInput(ValueError):
    """入力内容の誤り。メッセージはそのまま画面に出す。"""

    def __init__(self, message: str, field_key: str | None = None) -> None:
        super().__init__(message)
        # 直す項目。画面は、この項目の欄へ案内する
        self.field = field_key


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    # ほかの選択肢との違いと、使う場面
    note: str = ""


@dataclass(frozen=True)
class InputFile:
    """選ばれたファイルの名前とサイズ。中身は受け取らない。"""

    name: str
    size: int


@dataclass(frozen=True)
class SettingLine:
    """1件の依頼で使う値を、画面に見せる形にしたもの。自由に書いた文は文字数だけにする。"""

    key: str
    label: str
    text: str
    # 詳細設定が初期値と違うか
    changed: bool


@dataclass(frozen=True)
class When:
    """「ほかの項目でこれを選んだときだけ使う」という条件。"""

    key: str
    value: str


def parse_file(value: Any, label: str, key: str | None = None) -> InputFile:
    if not isinstance(value, dict) or set(value) != {"name", "size"}:
        raise InvalidInput(f"{label}を選んでください。", key)
    name, size = value["name"], value["size"]
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_FILE_NAME:
        raise InvalidInput(f"{label}の名前を読み取れませんでした。", key)
    if any(ch in name for ch in "/\\\0"):
        raise InvalidInput(f"{label}はファイル名だけで指定してください。", key)
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_FILE_SIZE:
        raise InvalidInput(f"{label}のサイズを読み取れませんでした。", key)
    return InputFile(name, size)


@dataclass(frozen=True, kw_only=True)
class Field:
    kind: ClassVar[str]

    key: str
    label: str
    # 詳細画面で常に見せる、短い説明
    summary: str
    # 「詳細説明」を開いたときの説明
    detail: str = ""
    # 実機側での元の名前
    original: str = ""
    # 範囲や初期値を決めた根拠
    basis: str = ""
    # 詳細画面だけに出す
    advanced: bool = False
    # ほかの項目の選択によって使う
    when: When | None = None
    # この項目に内容があるときは、自分を使わない
    yields_to: str | None = None

    def fail(self, cause: str, remedy: str) -> InvalidInput:
        """「項目名・原因・直し方」の順の説明。"""
        return InvalidInput(f"「{self.label}」{cause}{remedy}", self.key)

    @property
    def depends(self) -> bool:
        return self.when is not None or self.yields_to is not None

    def in_use(self, values: dict[str, Any]) -> bool:
        """いまの選択で、この項目を使うか。使わない項目は、確かめも送りもしない。"""
        if self.when is not None and values[self.when.key] != self.when.value:
            return False
        return self.yields_to is None or not values[self.yields_to]

    def check(self, value: Any) -> Any:
        """型と範囲を確かめ、扱いやすい形にして返す。"""
        raise NotImplementedError

    def initial(self, values: dict[str, Any]) -> Any:
        """送られてこなかったときの値。"""
        raise NotImplementedError

    def complete(self, values: dict[str, Any]) -> None:
        """すべての項目を読んだあとで、足りないものを確かめる。"""

    def show(self, values: dict[str, Any]) -> str:
        """画面に見せる値。"""
        raise NotImplementedError

    def changed(self, values: dict[str, Any]) -> bool:
        return self.advanced and values[self.key] != self.initial(values)

    def describe(self) -> dict[str, Any]:
        """画面へ渡す定義。"""
        return {
            "kind": self.kind,
            "key": self.key,
            "label": self.label,
            "summary": self.summary,
            "detail": self.detail,
            "original": self.original,
            "basis": self.basis,
            "advanced": self.advanced,
            "when": None if self.when is None else {"key": self.when.key, "value": self.when.value},
            "yields_to": self.yields_to,
        }


@dataclass(frozen=True, kw_only=True)
class TextField(Field):
    kind: ClassVar[str] = "text"

    limit: int
    example: str
    required: bool = False
    # この項目に内容があれば、空でもよい
    optional_with: str | None = None
    remedy: str = "内容を入力してください。"
    # 空のときの意味
    empty: str = "なし"

    def check(self, value: Any) -> str:
        if not isinstance(value, str):
            raise self.fail("を文字として読み取れません。", "文章で入力してください。")
        if len(value) > self.limit:
            raise self.fail(
                f"が長すぎます（いまは{len(value):,}文字）。",
                f"{self.limit:,}文字以内に短くしてください。",
            )
        # 空白だけのときは、空欄と同じに扱う。それ以外は1文字も変えない
        return value if value.strip() else ""

    def initial(self, values: dict[str, Any]) -> str:
        return ""

    def complete(self, values: dict[str, Any]) -> None:
        if not self.required or values[self.key]:
            return
        if self.optional_with is None or not values[self.optional_with]:
            raise self.fail("が空です。", self.remedy)

    def show(self, values: dict[str, Any]) -> str:
        length = len(values[self.key])
        return f"{length:,}文字" if length else self.empty

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "limit": self.limit,
            "example": self.example,
            "required": self.required,
            "optional_with": self.optional_with,
            "remedy": self.remedy,
            "empty": self.empty,
        }


@dataclass(frozen=True, kw_only=True)
class FileField(Field):
    kind: ClassVar[str] = "file"

    accept: str
    # 選べる数。1なら必ず1件、2以上ならその数まで（0件も可）
    many: int = 1
    remedy: str = "ファイルを選んでください。"

    def check(self, value: Any) -> Any:
        if self.many == 1:
            return parse_file(value, self.label, self.key)
        if not isinstance(value, list):
            raise self.fail("を読み取れません。", "もう一度選んでください。")
        if len(value) > self.many:
            raise self.fail("の数が多すぎます。", f"{self.many}枚までにしてください。")
        return [parse_file(item, self.label, self.key) for item in value]

    def initial(self, values: dict[str, Any]) -> Any:
        return None if self.many == 1 else []

    def complete(self, values: dict[str, Any]) -> None:
        if values[self.key] is None:
            raise self.fail("が選ばれていません。", self.remedy)

    def show(self, values: dict[str, Any]) -> str:
        value = values[self.key]
        if self.many == 1:
            return value.name
        return f"{len(value)}枚（{'、'.join(item.name for item in value)}）" if value else "なし"

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "accept": self.accept,
            "many": self.many,
            "remedy": self.remedy,
        }


@dataclass(frozen=True, kw_only=True)
class AttachedField(FileField):
    """先に転送した画像を、受付番号だけで受け取る項目。ファイル名、場所、URLは受け付けない。"""

    # 画面に出す、実際の制限
    limits: dict[str, Any]

    def check(self, value: Any) -> list[str]:
        if not isinstance(value, list):
            raise self.fail("を読み取れません。", "もう一度選んでください。")
        if len(value) > self.many:
            raise self.fail("の数が多すぎます。", f"{self.many}枚までにしてください。")
        if not all(isinstance(item, str) and REFERENCE.fullmatch(item) for item in value):
            raise self.fail("の受付番号を読み取れません。", "画像を選び直して、もう一度送ってください。")
        if len(set(value)) != len(value):
            raise self.fail("に、同じ受付番号が2つあります。", "画像を選び直してください。")
        return list(value)

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "transfer": self.limits}


@dataclass(frozen=True, kw_only=True)
class ChoiceField(Field):
    kind: ClassVar[str] = "choice"

    choices: tuple[Choice, ...]
    # None なら、必ず選んでもらう
    default: str | None = None
    # 選ぶと決まる縦横の大きさ（幅、高さ）。幅と高さがどれとも違えば「カスタム」と見せる
    sizes: dict[str, tuple[int, int]] = field(default_factory=dict)

    def label_of(self, value: str) -> str:
        return next(c.label for c in self.choices if c.value == value)

    def check(self, value: Any) -> str:
        if not isinstance(value, str) or value not in {c.value for c in self.choices}:
            raise self.fail("の選択を読み取れません。", "もう一度選んでください。")
        return value

    def initial(self, values: dict[str, Any]) -> str:
        if self.default is None:
            raise self.fail("が選ばれていません。", "候補から選んでください。")
        return self.default

    def _same_size(self, values: dict[str, Any]) -> str | None:
        size = (values["width"], values["height"])
        return next((name for name, preset in self.sizes.items() if preset == size), None)

    def complete(self, values: dict[str, Any]) -> None:
        # 幅と高さが別の候補と同じなら、その候補を選んだものとして扱う
        if self.sizes:
            values[self.key] = self._same_size(values) or values[self.key]

    def show(self, values: dict[str, Any]) -> str:
        if self.sizes and self._same_size(values) is None:
            return f"カスタム（{values['width']} × {values['height']}）"
        return self.label_of(values[self.key])

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "choices": [{"value": c.value, "label": c.label, "note": c.note} for c in self.choices],
            "default": self.default,
            "sizes": {name: list(size) for name, size in self.sizes.items()},
        }


def _exact(value: float) -> Decimal:
    """0.1 のような小数も、書いたとおりの値として比べるための形。"""
    return Decimal(value) if isinstance(value, int) else Decimal(repr(value))


@dataclass(frozen=True, kw_only=True)
class NumberField(Field):
    kind: ClassVar[str] = "number"

    low: float
    high: float
    # この幅の倍数だけを受け付ける
    step: float = 1
    # 画面の「−」「＋」で動かす幅。None なら step と同じ。step の倍数にする
    nudge: float | None = None
    # None は「自動」。0とは別の意味で扱う
    default: float | None = None
    # 「自動」を選んだときの扱い。空なら、自動は選べない
    auto: str = ""
    # 自動から「指定する」へ変えたときに、最初に入れておく値
    start: float | None = None
    unit: str = ""
    # 増やしたとき、減らしたときの傾向。増減に意味がなければ trend に書く
    up: str = ""
    down: str = ""
    trend: str = ""
    # 桁区切りを付けるか。シードのような番号には付けない
    grouped: bool = True
    # 初期値を、ほかの項目の選択に合わせる
    follows: str | None = None
    follow_values: dict[str, float] = field(default_factory=dict)

    @property
    def digits(self) -> int:
        """画面に見せる小数点以下の桁数。"""
        return max(0, -int(_exact(self.step).as_tuple().exponent))

    def number(self, value: Decimal | float, *, trim: bool = False) -> str:
        """桁区切りと小数点をそろえた表記。`trim` なら、末尾の 0 を省く。"""
        text = f"{value:{',' if self.grouped else ''}.{self.digits}f}"
        return text.rstrip("0").rstrip(".") if trim and "." in text else text

    @property
    def range_text(self) -> str:
        return f"{self.number(self.low, trim=True)}〜{self.number(self.high, trim=True)}"

    def check(self, value: Any) -> float | None:
        if value is None and self.auto:
            return None
        if value is None:
            raise self.fail(
                "が空です。", f"{self.range_text}の数値を入力するか、初期値に戻してください。"
            )
        # True と False は、Pythonでは整数の仲間なので先に除く
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise self.fail("を数値として読み取れません。", "半角の数字で入力してください。")
        number, low, high, step = map(_exact, (value, self.low, self.high, self.step))
        shown = str(value) if abs(number) < 10**15 else "大きすぎる数値"
        if not low <= number <= high:
            raise self.fail(
                f"は{self.range_text}の範囲で指定します（いまの値：{shown}）。",
                "範囲内の数値に直してください。",
            )
        rest = (number - low) % step
        if rest:
            near = [number - rest, number - rest + step]
            examples = "か".join(self.number(n, trim=True) for n in near if n <= high)
            raise self.fail(
                f"は{self.step_text}指定します（いまの値：{shown}）。",
                f"たとえば{examples}にしてください。",
            )
        # 0 を足して、-0.0 を 0.0 にそろえる
        return float(number) + 0.0 if self.digits else int(number)

    @property
    def step_text(self) -> str:
        if self.step == 1:
            return "整数で"
        if self.digits == 0 and self.low % self.step == 0:
            return f"{self.step}の倍数で"
        return f"{self.number(self.step, trim=True)}刻みで"

    @property
    def depends(self) -> bool:
        return super().depends or self.follows is not None

    def initial(self, values: dict[str, Any]) -> float | None:
        if self.follows is not None:
            return self.follow_values[values[self.follows]]
        return self.default

    def show(self, values: dict[str, Any]) -> str:
        value = values[self.key]
        return f"自動（{self.auto}）" if value is None else f"{self.number(value)}{self.unit}"

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "low": self.low,
            "high": self.high,
            "step": self.step,
            "nudge": self.nudge or self.step,
            "digits": self.digits,
            "default": self.default,
            "auto": self.auto,
            "start": self.start,
            "unit": self.unit,
            "up": self.up,
            "down": self.down,
            "trend": self.trend,
            "grouped": self.grouped,
            "range_text": self.range_text,
            "step_text": self.step_text,
            "follows": self.follows,
            "follow_values": self.follow_values,
        }


@dataclass(frozen=True)
class Form:
    """1つの用途（画像は「新規生成」と「編集」のそれぞれ）の入力項目。"""

    id: str
    service: str
    fields: tuple[Field, ...]

    def find(self, key: str) -> Field:
        return next(f for f in self.fields if f.key == key)

    def _unused(self, f: Field) -> InvalidInput:
        if f.when is not None:
            source = self.find(f.when.key)
            assert isinstance(source, ChoiceField)
            return f.fail(
                "は、いまの選択では使いません。",
                f"「{source.label}」で「{source.label_of(f.when.value)}」を選んだときだけ送れます。",
            )
        other = self.find(f.yields_to or "")
        return f.fail(f"と「{other.label}」は、同時に使えません。", "どちらか一方だけを送ってください。")

    def read(self, params: dict[str, Any]) -> dict[str, Any]:
        """届いた値を確かめ、すべての項目の値をそろえて返す。"""
        if set(params) - {f.key for f in self.fields}:
            raise InvalidInput("対応していない入力項目が含まれています。")
        values: dict[str, Any] = {}
        # どれを使うかを決める項目から先に読む
        for f in sorted(self.fields, key=lambda f: f.depends):
            if not f.in_use(values):
                if f.key in params:
                    raise self._unused(f)
                values[f.key] = None
            elif f.key in params:
                values[f.key] = f.check(params[f.key])
            else:
                values[f.key] = f.initial(values)
        for f in self.fields:
            if f.in_use(values):
                f.complete(values)
        return {f.key: values[f.key] for f in self.fields}

    def lines(self, values: dict[str, Any]) -> tuple[SettingLine, ...]:
        return tuple(
            SettingLine(f.key, f.label, f.show(values), f.changed(values))
            for f in self.fields
            if f.in_use(values)
        )

    def describe(self) -> dict[str, Any]:
        return {"service": self.service, "fields": [f.describe() for f in self.fields]}
