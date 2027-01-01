"""各AIの入力項目。画面とAPIで同じ定義を使い、決めた項目以外は受け付けない。

ここに書くのは試作版の定義で、実機に渡した結果は確かめていない。
- `original` は、実機をつなぐときに値を渡す先の名前。
- `basis` は、初期値や範囲をどこから決めたか。資料に書かれていないものは「試作版の設定」とする。
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from .fields import (
    AttachedField,
    Choice,
    ChoiceField,
    Field,
    FileField,
    Form,
    InputFile,
    InvalidInput,
    NumberField,
    SettingLine,
    TextField,
    When,
    parse_file,
)
from .limits import CONTEXT_TOKENS, IMAGES

__all__ = [
    "FORMS",
    "LIVE_FORMS",
    "InputFile",
    "InvalidInput",
    "JobRequest",
    "SettingLine",
    "parse_file",
    "parse_job",
    "parse_live_chat",
    "shorten",
]

# 根拠として参照した資料。採用する版が決まったら、実機へつなぐ前に照合し直す
_GEMMA = "Gemma 4 31B IT のモデルカード（2026年12月確認）"
_LLAMA = "llama-server の README（2026年12月確認）"
_IRODORI = "Irodori-TTS-Server の README と Irodori-TTS の解説（2026年12月確認）"
_COMFY = "ComfyUI の Qwen-Image-2.1 の解説（2026年12月確認）"
_ACE = "ACE Music V1 Flash の解説（2026年12月確認）"
_SHEET = "SheetSage2 のモデルカード（2026年12月確認）"


# --- 会話 -------------------------------------------------------------

CHAT = Form(
    "chat",
    "chat",
    (
        TextField(
            key="message",
            label="メッセージ",
            summary="質問や依頼を書きます。画像を添えて、注目してほしい部分を指定することもできます。",
            example="この文章を、やさしい日本語に直してください。",
            detail="長い資料は、いくつかに分けて送ってください。送信すると、この欄は空になります。",
            original="messages（role: user）",
            basis="文字数の上限は試作版の設定。",
            limit=4000,
            required=True,
            optional_with="images",
            remedy="質問や依頼を書くか、画像を添えてください。",
        ),
        FileField(
            key="images",
            label="添付画像",
            summary="画像の内容について聞きたいときに添えます。4枚まで選べます。",
            detail="画像を文章より先に渡すと、内容を踏まえた返答になりやすいとされています。"
            "実機では、画像、メッセージの順に渡します。",
            original="messages（image_url）",
            basis=f"渡す順番は{_GEMMA}による。枚数の上限は試作版の設定。",
            accept="image/*",
            many=4,
        ),
        TextField(
            key="system",
            label="会話の基本指示",
            summary="回答の口調や進め方を、会話全体に効く指示として書きます。"
            "空欄なら、何も指定しません。",
            example="最初に結論を述べ、必要なら数式を使って説明する",
            detail="同じお願いを、メッセージのたびに書かなくても済みます。"
            "会話の途中で変えると、次の返答から新しい指示を使います。送信しても消えません。",
            original="messages（role: system）",
            basis=f"system の指示に対応していることは{_GEMMA}による。文字数の上限は試作版の設定。",
            advanced=True,
            limit=1000,
        ),
        NumberField(
            key="temperature",
            label="表現の多様さ（温度）",
            summary="次の言葉を選ぶときの、ばらつきの大きさです。"
            "低いと候補が絞られ、高いと表現が変化しやすくなります。",
            detail="正確さを優先したい質問では低め、案出しや創作では高めが向いています。"
            "0にすると、そのつど最も選ばれやすい言葉だけを選びます。",
            original="temperature",
            basis=f"初期値 1.0 は{_GEMMA}の推奨値。範囲と刻みは試作版の設定。",
            advanced=True,
            low=0,
            high=2,
            step=0.1,
            default=1.0,
            up="言い回しや発想に変化が出ます。高すぎると、話がそれることがあります。",
            down="毎回似た、安定した答えになりやすくなります。",
        ),
        NumberField(
            key="top_p",
            label="候補に含める確率の合計（Top P）",
            summary="選ばれやすい候補から順に確率を足し、合計がこの値に届いたところまでを候補に残します。",
            detail="0.95なら、確率の合計が95％になるまでの候補から選びます。"
            "1にすると、この絞り込みをしません。"
            "「表現の多様さ」と一緒に変えると違いが分かりにくいため、片方ずつ試すのがおすすめです。",
            original="top_p",
            basis=f"初期値 0.95 は{_GEMMA}の推奨値。1で絞り込まなくなる扱いは{_LLAMA}による。"
            "範囲と刻みは試作版の設定。",
            advanced=True,
            low=0.01,
            high=1,
            step=0.01,
            nudge=0.05,
            default=0.95,
            up="候補が増え、表現の幅が広がります。",
            down="候補が減り、よくある言い方に絞られます。",
        ),
        NumberField(
            key="top_k",
            label="候補数の上限（Top K）",
            summary="次の言葉を選ぶときに、確率の高い候補を何個まで残すかを決めます。",
            detail="0は「候補が0個」ではなく、「個数では絞り込まない」という意味です。",
            original="top_k",
            basis=f"初期値 64 は{_GEMMA}の推奨値。0で絞り込まなくなる扱いは{_LLAMA}による。"
            "上限は試作版の設定。",
            advanced=True,
            low=0,
            high=500,
            nudge=10,
            default=64,
            unit="個",
            up="珍しい言葉も候補に入り、変化が出やすくなります。",
            down="候補が減り、決まった言い方になりやすくなります。ただし、0だけは絞り込みなしです。",
        ),
        NumberField(
            key="max_tokens",
            label="返答の長さの上限",
            summary="1回の返答で作る量の上限を、トークンという単位で決めます。文字数とは一致しません。",
            detail="トークンは、AIが文章を扱うときの単位です。"
            "よく使う言葉がまとめて1トークンになることも、"
            "1文字が複数のトークンになることもあります。"
            "上限を増やしても、必ず長い返答になるわけではありません。",
            original="max_tokens（llama-server の起動時の設定では n-predict）",
            basis=f"初期値と範囲は試作版の設定。{_LLAMA}では、初期値は上限なし。",
            advanced=True,
            low=64,
            high=8192,
            nudge=256,
            default=2048,
            unit="トークン",
            up="長い返答でも、途中で切れにくくなります。終わるまでの時間は延びることがあります。",
            down="返答が短く収まります。短すぎると、文の途中で切れることがあります。",
        ),
    ),
)


def _live(f: Field) -> Field:
    """実モデル用の会話。項目、範囲、初期値は同じで、画像の中身を送ることと、文脈枠の説明が加わる。"""
    if f.key == "images":
        assert isinstance(f, FileField)
        return AttachedField(
            key=f.key,
            label=f.label,
            summary=f.summary,
            detail=f"{IMAGES.text}画像、メッセージの順にAIへ渡します。"
            "撮影時の向きの情報は反映しません。向きが違って見える写真は、回転して保存し直してから選んでください。",
            original=f.original,
            basis=f"渡す順番は{_GEMMA}による。大きさと枚数の上限は、この画面の設定。",
            accept="image/jpeg,image/png",
            many=IMAGES.count,
            limits=IMAGES.describe(),
        )
    if f.key == "max_tokens":
        return replace(
            f,
            detail=f"{f.detail}会話の基本指示、これまでの会話、画像、今回の入力、返答を合わせて、"
            f"{CONTEXT_TOKENS:,}トークンに収める必要があります。収まらないときは、送る前にお知らせします。",
        )
    return f


CHAT_LIVE = replace(CHAT, fields=tuple(_live(f) for f in CHAT.fields))


# --- 音声読み上げ -----------------------------------------------------

VOICES = (
    Choice("female_calm", "落ち着いた女性", "案内や説明を、聞き取りやすく伝えたいときに。"),
    Choice("female_bright", "明るい女性", "お知らせや紹介を、元気よく伝えたいときに。"),
    Choice("male_calm", "落ち着いた男性", "解説や報告を、低めの声で伝えたいときに。"),
    Choice("male_young", "若い男性", "親しみやすく話しかけたいときに。"),
    Choice("narrator", "ナレーター", "動画やスライドに、語りを付けたいときに。"),
)

STYLES = (
    Choice("normal", "ふつう", "感情を強く出さず、自然に読みます。"),
    Choice("happy", "うれしそうに", "良い知らせや、お礼の言葉に。"),
    Choice("sad", "悲しそうに", "お詫びや、しんみりした場面に。"),
    Choice("gentle", "やさしく", "子ども向けの文章や、寄り添う言葉に。"),
    Choice("whisper", "ささやくように", "静かな場面や、内緒話に。"),
    Choice("strong", "力強く", "呼びかけや、決意を伝える文章に。"),
)

SEED_MAX = 2**31 - 1


def _seed(detail: str, original: str, basis: str) -> NumberField:
    return NumberField(
        key="seed",
        label="乱数シード",
        summary="仕上がりのもとになる番号です。同じ条件で比べたいときに、番号を固定します。",
        detail=f"{detail}0も番号の一つで、「自動」とは違います。",
        original=original,
        basis=basis,
        advanced=True,
        low=0,
        high=SEED_MAX,
        auto="実行ごとに選ぶ",
        start=1234,
        trend="数の大小に意味はありません。番号を変えると、別の仕上がりになります。",
        grouped=False,
    )


TTS = Form(
    "tts",
    "tts",
    (
        TextField(
            key="text",
            label="本文",
            summary="実際に読み上げる文章です。声質や感情の指定は、別の欄に書きます。",
            example="本日はお越しいただき、ありがとうございます。",
            detail="一度に作れる音声は60秒までです。"
            "実機では、長い文章を句読点や改行のところで区切り、続けて読み上げます。",
            original="input",
            basis=f"区切り方と60秒の上限は{_IRODORI}による。文字数の上限は試作版の設定。",
            limit=1000,
            required=True,
        ),
        ChoiceField(
            key="voice",
            label="声質",
            summary="だれのような声で読むかを、用意した候補から選びます。",
            detail="実機の Irodori-TTS には、はじめから用意された声がありません。"
            "実機へつなぐときに、それぞれの候補へ、合う録音か説明の文章を割り当てます。",
            original="voice",
            basis="候補の種類は試作版の設定。",
            choices=VOICES,
            when=When("voice_source", "preset"),
        ),
        ChoiceField(
            key="style",
            label="話し方",
            summary="どんな調子で話すかを、用意した候補から選びます。",
            detail="実機では、選んだ調子を説明する文に置き換えて渡します。"
            "「話し方の説明」を書いたときは、その説明だけを使い、ここの選択は使いません。",
            original="irodori.style_caption",
            basis="候補の種類は試作版の設定。",
            choices=STYLES,
            yields_to="style_text",
        ),
        ChoiceField(
            key="voice_source",
            label="声質の指定方法",
            summary="声をどうやって決めるかを、一つだけ選びます。"
            "選んだ方法だけを使い、組み合わせては使いません。",
            detail="選ばなかった方法に入れた内容は、消えずに残ります。選び直すと、また使えます。",
            original="voice ／ irodori.voice_caption ／ irodori.ref_wavs",
            basis=f"声の指定は一つだけという扱いは{_IRODORI}による。",
            advanced=True,
            default="preset",
            choices=(
                Choice("preset", "用意された候補", "上の「声質」から選びます。手早く決めたいときに。"),
                Choice(
                    "caption",
                    "文章で指定",
                    "声の高さや質感を文章で伝えます。候補に合う声がないときに。",
                ),
                Choice(
                    "reference",
                    "参考音声",
                    "手元の録音に似た声にします。いつも同じ声で読ませたいときに。",
                ),
            ),
        ),
        TextField(
            key="voice_text",
            label="声質の説明",
            summary="声の高さ、年齢の印象、質感を文章で書きます。感情や速さは、ほかの欄で指定します。",
            example="少し低めで、柔らかく落ち着いた声",
            detail="書いたとおりの声になるとは限りません。短い文章で試し、少しずつ直してください。",
            original="irodori.voice_caption",
            basis=f"声そのものの特徴だけを書く分け方は{_IRODORI}による。"
            "文字数の上限は試作版の設定（モデル側の上限は256トークン）。",
            advanced=True,
            when=When("voice_source", "caption"),
            limit=150,
            required=True,
            remedy="声の特徴を書くか、「声質の指定方法」を選び直してください。",
        ),
        FileField(
            key="voice_file",
            label="参考音声",
            summary="声質の参考にする録音を選びます。この試作版で行うのは、選択とプレビューだけです。",
            detail="雑音の少ない録音を、30秒以上使うのがよいとされています。"
            "使えるのは1秒以上、2分までです。"
            "ほかの人の声を使うときは、必ず本人の許可を得てください。",
            original="irodori.ref_wavs",
            basis=f"長さの目安は{_IRODORI}とモデルカードによる。",
            advanced=True,
            when=When("voice_source", "reference"),
            accept="audio/*,.wav,.mp3,.flac,.m4a,.ogg,.opus,.aac",
            remedy="ファイルを選ぶか、「声質の指定方法」を選び直してください。",
        ),
        TextField(
            key="style_text",
            label="話し方の説明",
            summary="感情、間の取り方、語尾などを文章で書きます。"
            "書いたときは、上の「話し方」の候補ではなく、この説明を使います。",
            example="うれしさを抑えながら、最後は少し弾むように",
            detail="感情、速さ、声の大きさ、抑揚を書くと伝わりやすくなります。"
            "声の高さや年齢など、声そのものの特徴は「声質の説明」に書きます。"
            "空欄に戻すと、「話し方」の候補を使います。",
            original="irodori.style_caption",
            basis=f"書き分け方は{_IRODORI}による。"
            "文字数の上限は試作版の設定（モデル側の上限は256トークン）。",
            advanced=True,
            limit=150,
        ),
        NumberField(
            key="speed",
            label="読み上げ速度",
            summary="1倍を基準に、話す速さを変えます。",
            detail="まずは0.85〜1.1倍くらいの、小さな変更から試してください。"
            "大きく変えると、不自然に聞こえることがあります。",
            original="speed",
            basis=f"範囲は{_IRODORI}による。初期値は、長さを変えない1倍。"
            "試す幅の目安は、同じ資料にある長さの倍率（0.9〜1.2）からの換算。刻みは試作版の設定。",
            advanced=True,
            low=0.25,
            high=4,
            step=0.05,
            default=1.0,
            unit="倍",
            up="速く話します。読み上げ時間は短くなる傾向があります。",
            down="ゆっくり話します。読み上げ時間は長くなる傾向があります。",
        ),
        NumberField(
            key="steps",
            label="音声の生成ステップ数",
            summary="音声を少しずつ整えていく、反復の回数です。",
            detail="急いで試すときは減らし、仕上げるときに標準へ戻す使い方ができます。",
            original="irodori.num_steps",
            basis=f"初期値 40 は{_IRODORI}の標準値。範囲は試作版の設定。",
            advanced=True,
            low=4,
            high=100,
            nudge=5,
            default=40,
            unit="回",
            up="作る時間が延びます。一定以上では、聞こえ方の違いが小さくなることがあります。",
            down="早く終わりますが、音が粗くなることがあります。",
        ),
        _seed(
            "本文やほかの設定が変わると、同じ番号でも仕上がりは変わります。",
            "irodori.seed",
            f"省くと実行ごとに選ぶ扱いは{_IRODORI}による。範囲は試作版の設定。",
        ),
    ),
)


# --- 画像生成・編集 ---------------------------------------------------

IMAGE_PRESETS = {"landscape": (1216, 832), "square": (1024, 1024), "portrait": (832, 1216)}

_MODE = ChoiceField(
    key="mode",
    label="作り方",
    summary="文章から新しく作るか、手元の画像を編集するかを選びます。",
    detail="新規生成と編集の入力は、別々に残ります。切り替えても消えません。",
    choices=(
        Choice("new", "新規生成", "文章だけから、新しい画像を作ります。"),
        Choice("edit", "手元の画像を編集", "手元の写真やイラストの、一部を変えます。"),
    ),
)

_BIGGER = "細かく描けますが、時間とVRAM（GPUのメモリー）を多く使います。"
_SMALLER = "早く終わりますが、細部が粗くなります。"
_SIZE_DETAIL = (
    "32の倍数で指定します。このモデルが得意なのは 2048 × 2048 くらいまでで、"
    "4Kのように大きく超えると、指示どおりに描けなくなるとされています。このため、1辺を2048までにしています。"
)
_SIZE_BASIS = (
    f"1辺の上限は{_COMFY}にある目安（2048 × 2048）に、32の倍数は同じ解説の編集時の決まりに合わせた。"
    "下限は試作版の設定。"
)


def _side(key: str, label: str, side: str, summary: str, **options: Any) -> NumberField:
    return NumberField(
        key=key,
        label=label,
        summary=f"画像の{side}の大きさを、ピクセル（画像を作る点の数）で指定します。{summary}",
        detail=_SIZE_DETAIL,
        original=key,
        basis=_SIZE_BASIS,
        advanced=True,
        low=512,
        high=2048,
        step=32,
        nudge=64,
        unit="ピクセル",
        up=_BIGGER,
        down=_SMALLER,
        grouped=False,
        **options,
    )


def _image_steps(detail: str) -> NumberField:
    return NumberField(
        key="steps",
        label="生成ステップ数",
        summary="画像を少しずつ整えていく、反復の回数です。",
        detail=detail,
        original="steps",
        basis=f"初期値 25 は{_COMFY}の標準ワークフロー。範囲は試作版の設定。",
        advanced=True,
        low=1,
        high=60,
        nudge=5,
        default=25,
        unit="回",
        up="処理時間が延びます。細部が整うこともあれば、見た目がほとんど変わらないこともあります。",
        down="早く終わります。少なすぎると、形が崩れたり粗くなったりします。",
    )


_CFG = NumberField(
    key="cfg",
    label="指示の反映の強さ（CFG）",
    summary="文章の指示を、どれくらい強く反映するかの倍率です。",
    detail="Qwen-Image-2.1 は、1で使う前提で公開されています。"
    "2にすると細かい指示に従いやすくなる代わりに、輪郭が硬くなるとされています。"
    "5では画質が大きく落ち、0.5では画像が崩れるとされているため、1〜5だけを選べるようにしています。",
    original="cfg",
    basis=f"初期値 1.0 は{_COMFY}の標準ワークフロー。範囲は、同じ解説にある画質の説明をもとに決めた。刻みは試作版の設定。",
    advanced=True,
    low=1,
    high=5,
    step=0.1,
    nudge=0.5,
    default=1.0,
    unit="倍",
    up="細かい指示に従いやすくなります。強すぎると、色や質感が不自然になることがあります。",
    down="1に近いほど、自然な色や質感になりやすくなります。",
)

_IMAGE_SEED = _seed(
    "番号を固定して、指示文か設定を一つだけ変えると、違いを比べやすくなります。",
    "seed",
    f"固定して比べる使い方は{_COMFY}による。自動の扱いと範囲は試作版の設定。",
)

IMAGE_NEW = Form(
    "image_new",
    "image",
    (
        _MODE,
        TextField(
            key="prompt",
            label="作りたい画像の説明",
            summary="何を、どんな画風と構図で描くかを文章で書きます。",
            example="湖のほとりの山並み。夕暮れ、水彩画のような色合い。",
            detail="「被写体」「背景」「画風（写真、水彩画など）」「構図（正面、見下ろすなど）」を"
            "入れると、希望が伝わりやすくなります。",
            original="prompt",
            basis="文字数の上限は試作版の設定。",
            limit=1000,
            required=True,
        ),
        ChoiceField(
            key="size",
            label="画像の形",
            summary="仕上がりの縦横の形を選びます。",
            detail="形を選ぶと、幅と高さが決まります。"
            "詳細設定で幅や高さを変えると「カスタム」になり、形を選び直すと候補の大きさに戻ります。",
            original="width ／ height",
            basis="候補の大きさは試作版の設定。",
            choices=(
                Choice("landscape", "横長（1216 × 832）", "風景や、スライドの挿絵に。"),
                Choice("square", "正方形（1024 × 1024）", "アイコンや、SNSの投稿に。"),
                Choice("portrait", "縦長（832 × 1216）", "人物の全身や、ポスターに。"),
            ),
            sizes=IMAGE_PRESETS,
        ),
        _side(
            "width",
            "出力の幅",
            "横",
            "「画像の形」に合わせて入り、変えると「カスタム」になります。",
            follows="size",
            follow_values={name: size[0] for name, size in IMAGE_PRESETS.items()},
        ),
        _side(
            "height",
            "出力の高さ",
            "縦",
            "「画像の形」に合わせて入り、変えると「カスタム」になります。",
            follows="size",
            follow_values={name: size[1] for name, size in IMAGE_PRESETS.items()},
        ),
        _image_steps(
            "標準は25回です。手や指などの細かい部分が崩れるときに、30〜40回へ増やして試します。"
        ),
        _CFG,
        _IMAGE_SEED,
    ),
)

IMAGE_EDIT = Form(
    "image_edit",
    "image",
    (
        _MODE,
        FileField(
            key="source",
            label="編集する画像",
            summary="もとにする画像を、手元から1枚選びます。手元のファイルは変わりません。",
            detail="ComfyUI の標準ワークフローでは複数の画像を参照できますが、この画面で使うのは1枚です。",
            original="image_1",
            accept="image/*",
        ),
        TextField(
            key="prompt",
            label="編集の指示",
            summary="変えたい部分と、そのまま残したい部分を文章で書きます。",
            example="空だけを夕焼けに変え、山と湖はそのまま残してください。",
            detail="一度にたくさん変えるより、一つずつ指示したほうが、残したい部分が変わりにくくなります。",
            original="prompt",
            basis="文字数の上限は試作版の設定。",
            limit=1000,
            required=True,
        ),
        ChoiceField(
            key="size",
            label="出力の大きさ",
            summary="仕上がりの大きさを、元の画像に合わせるか、自分で決めるかを選びます。",
            detail="元の画像に合わせるときは、縦横を32の倍数にそろえます。",
            original="resolution ／ custom_size",
            basis=f"元の画像に合わせる扱いは{_COMFY}による。",
            advanced=True,
            default="auto",
            choices=(
                Choice("auto", "自動（元の画像に合わせる）", "元の画像と、ほぼ同じ大きさにします。"),
                Choice(
                    "custom",
                    "幅と高さを指定する",
                    "大きさを変えたいときに。元の画像と縦横の比が違うと、構図がずれることがあります。",
                ),
            ),
        ),
        _side("width", "出力の幅", "横", "", when=When("size", "custom"), default=1024),
        _side("height", "出力の高さ", "縦", "", when=When("size", "custom"), default=1024),
        _image_steps(
            "標準は25回です。一部だけを変える編集なら、4〜8回でも足りることがあるとされています。"
            "画像全体を描き直すときは、減らさずに使います。"
        ),
        _CFG,
        _IMAGE_SEED,
    ),
)


# --- 楽曲 -------------------------------------------------------------

_MAJOR = {
    "C": "ハ", "D♭": "変ニ", "D": "ニ", "E♭": "変ホ", "E": "ホ", "F": "ヘ",
    "F#": "嬰ヘ", "G": "ト", "A♭": "変イ", "A": "イ", "B♭": "変ロ", "B": "ロ",
}  # fmt: skip
_MINOR = {
    "C": "ハ", "C#": "嬰ハ", "D": "ニ", "E♭": "変ホ", "E": "ホ", "F": "ヘ",
    "F#": "嬰ヘ", "G": "ト", "G#": "嬰ト", "A": "イ", "B♭": "変ロ", "B": "ロ",
}  # fmt: skip

_KEYS = (
    Choice("auto", "自動（曲の計画に任せる）", "説明や歌詞に合う調を、AIが選びます。迷ったときに。"),
    *(
        Choice(f"{key} major", f"{name}長調（{key} major）", "長調です。明るい印象になりやすい調です。")
        for key, name in _MAJOR.items()
    ),
    *(
        Choice(f"{key} minor", f"{name}短調（{key} minor）", "短調です。物悲しい印象になりやすい調です。")
        for key, name in _MINOR.items()
    ),
)

MUSIC = Form(
    "music",
    "music",
    (
        TextField(
            key="description",
            label="曲の説明",
            summary="ジャンル、楽器、雰囲気など、曲全体の希望を書きます。",
            example="朝の散歩に合う、明るくゆったりしたアコースティックギターの曲。",
            detail="ここに書いたテンポや調は、希望として扱われます。"
            "はっきり決めたいときは、詳細設定で指定してください。",
            original="caption",
            basis=f"説明と設定の扱いの違いは{_ACE}による。文字数の上限は試作版の設定。",
            limit=500,
            required=True,
        ),
        TextField(
            key="lyrics",
            label="歌詞",
            summary="歌わせたい文章を書きます。空欄のままなら、歌のない曲として扱います。",
            example="朝の光が 窓をたたく",
            detail="1行に1フレーズずつ書きます。[Verse]（Aメロ）や [Chorus]（サビ）のように、"
            "角かっこの印で曲の構成を伝えられます。サビを繰り返すときは、繰り返す分も書いてください。",
            original="lyrics",
            basis=f"書き方は{_ACE}による。文字数の上限は試作版の設定。",
            limit=3000,
            empty="なし（歌のない曲）",
        ),
        NumberField(
            key="duration",
            label="目標の長さ",
            summary="曲の長さの目安を、秒で指定します。実際の長さは前後することがあります。",
            detail="歌詞が少ないと、目標より早く終わることがあるとされています。"
            "3分の曲なら180秒です。",
            original="duration",
            basis=f"上限の600秒と、自動では30秒以上になる扱いは{_ACE}による。",
            advanced=True,
            low=30,
            high=600,
            nudge=30,
            auto="曲の計画に任せる",
            start=60,
            unit="秒",
            up="長い曲になります。作る時間も延びます。",
            down="短い曲になります。歌詞が長いと、途中で終わることがあります。",
        ),
        NumberField(
            key="bpm",
            label="テンポ（BPM）",
            summary="1分間の拍の数です。大きいほど、拍が速くなります。",
            detail="目安は、ゆったりしたバラードで60〜80、ポップスで100〜130、速いダンス曲で140以上です。",
            original="bpm",
            basis="範囲は試作版の設定。目安の速さは一般的な例。",
            advanced=True,
            low=40,
            high=240,
            nudge=5,
            auto="曲の計画に任せる",
            start=120,
            unit=" BPM",
            up="速く、勢いのある曲になります。",
            down="ゆったりした曲になります。",
        ),
        ChoiceField(
            key="key",
            label="調",
            summary="曲の中心になる音と、長調・短調の別を選びます。"
            "長調は明るい印象、短調は物悲しい印象になりやすいとされます。",
            detail="歌いやすい高さや、楽器で弾きやすい調に合わせたいときに指定します。",
            original="keyscale",
            basis=f"書き方は{_ACE}による。選べる調は試作版の設定。",
            advanced=True,
            default="auto",
            choices=_KEYS,
        ),
        ChoiceField(
            key="meter",
            label="拍子",
            summary="拍を何拍ずつまとめるかを選びます。曲のリズムの土台になります。",
            detail="体を揺らしたり手をたたいたりするときの、「1、2、3、4」という数え方に当たります。",
            original="timesignature",
            basis=f"選べる拍子は{_ACE}に例があるもの。",
            advanced=True,
            default="auto",
            choices=(
                Choice("auto", "自動（曲の計画に任せる）", "説明に合う拍子を、AIが選びます。迷ったときに。"),
                Choice("4/4", "4分の4拍子", "4拍ずつ数えます。ポップスやロックなど、多くの曲に。"),
                Choice("3/4", "4分の3拍子", "3拍ずつ数えます。ワルツのような、回る感じの曲に。"),
                Choice("6/8", "8分の6拍子", "細かい6拍を2つに分けて数えます。ゆったり揺れる曲に。"),
            ),
        ),
        _seed(
            "同じ結果を保証するものではありません。"
            "版や計算の設定、同時に作る曲の数が違うと、同じ番号でも別の曲になるとされています。",
            "seed",
            f"自動の扱いと、同じ曲になる条件は{_ACE}による。範囲は試作版の設定。",
        ),
    ),
)


# --- 採譜 -------------------------------------------------------------

# デモに見本のファイルがある形式
SAMPLE_OUTPUT = "musicxml"
_NO_SAMPLE = "この試作版で行うのは、選択の確認だけです。"

SCORE = Form(
    "score",
    "score",
    (
        FileField(
            key="source",
            label="採譜する音声",
            summary="譜面にしたい音声を、手元から選びます。文章の入力はいりません。",
            detail="旋律がはっきり聞こえる録音のほうが、譜面にしやすくなります。"
            "実機では、左右の音を一つにまとめてから採譜します。",
            original="audio",
            basis=f"音をまとめる扱いは{_SHEET}による。",
            accept="audio/*,.wav,.mp3,.flac,.m4a,.ogg",
        ),
        ChoiceField(
            key="content",
            label="譜面に含める内容",
            summary="譜面に何を残すかを選びます。",
            detail="「旋律のみ」では、歌と楽器の旋律を残し、コードの表記と伴奏を省きます。",
            original="--melody-only",
            basis=f"2つの違いは{_SHEET}による。",
            advanced=True,
            default="full",
            choices=(
                Choice("full", "旋律とコード", "コードを見ながら、伴奏を付けたり弾き語りをしたりするときに。"),
                Choice("melody", "旋律のみ", "旋律だけを、歌ったり楽器で吹いたりするときに。"),
            ),
        ),
        ChoiceField(
            key="output",
            label="受け取るファイル",
            summary="採譜した結果を、どの形式のファイルで受け取るかを選びます。採譜の仕方は変わりません。",
            detail="実機の SheetSage2 は、ABC（score.abc）、MIDI（transcription.mid）、"
            "時刻付きの解析結果（events.json）などを作ります。MusicXML は作りません。",
            original="score.abc ／ transcription.mid ／ events.json",
            basis=f"作られるファイルは{_SHEET}による。MusicXML は試作版の見本。",
            advanced=True,
            default=SAMPLE_OUTPUT,
            choices=(
                Choice(
                    SAMPLE_OUTPUT,
                    "MusicXML（デモの見本）",
                    "この試作版だけの形式です。同梱の見本譜面を表示し、手元に保存できます。",
                ),
                Choice("abc", "ABC", f"譜面を文字で書き表した形式。テキストで直したいときに。{_NO_SAMPLE}"),
                Choice("midi", "MIDI", f"音の高さと長さの情報。音楽ソフトで編集したいときに。{_NO_SAMPLE}"),
                Choice(
                    "json",
                    "JSON",
                    f"何秒にどの音やコードがあるかの記録。ほかのプログラムで使うときに。{_NO_SAMPLE}",
                ),
            ),
        ),
    ),
)

FORMS: dict[str, Form] = {
    form.id: form for form in (CHAT, TTS, IMAGE_NEW, IMAGE_EDIT, MUSIC, SCORE)
}
# 実モデル用の画面で使う入力項目。つないでいないAIのものは渡さない
LIVE_FORMS: dict[str, Form] = {CHAT_LIVE.id: CHAT_LIVE}


# --- 依頼の受け付け ---------------------------------------------------


@dataclass(frozen=True)
class JobRequest:
    service: str
    kind: str
    title: str
    # ログ用の説明。入力文そのものは含めない
    log_label: str
    # すべての項目の値。送られてこなかった項目にも、初期値が入っている
    params: dict[str, Any] = field(default_factory=dict)
    # 受け付けた時点の設定。あとから画面で何を変えても、この依頼の値は変わらない
    settings: tuple[SettingLine, ...] = ()


def shorten(text: str, limit: int = 18) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _count(label: str, text: str) -> str:
    return f"{label} {len(text)}文字"


def _choice_text(form: Form, key: str, values: dict[str, Any]) -> str:
    chosen: Field = form.find(key)
    return chosen.show(values)


# 種類、題名、ログの見出し、ログに書く内容（入力文は文字数だけ）
_Summary = tuple[str, str, str, list[str]]


def _chat(v: dict[str, Any]) -> _Summary:
    parts = [_count("入力", v["message"])]
    if v["images"]:
        parts.append(f"添付 {len(v['images'])}件")
    return "reply", "会話への返答", "会話への返答", parts


def _tts(v: dict[str, Any]) -> _Summary:
    voice = {
        "preset": lambda: _choice_text(TTS, "voice", v),
        "caption": lambda: "声質は文章で指定",
        "reference": lambda: "声質は参考音声で指定",
    }[v["voice_source"]]()
    style = "話し方は文章で指定" if v["style_text"] else _choice_text(TTS, "style", v)
    title = f"読み上げ「{shorten(v['text'])}」"
    return "speech", title, "読み上げ", [_count("本文", v["text"]), voice, style]


def _image_new(v: dict[str, Any]) -> _Summary:
    parts = [_count("説明", v["prompt"]), _choice_text(IMAGE_NEW, "size", v)]
    return "generate", f"画像生成「{shorten(v['prompt'])}」", "画像生成", parts


def _image_edit(v: dict[str, Any]) -> _Summary:
    name = v["source"].name
    return "edit", f"画像編集「{name}」", "画像編集", [name, _count("指示", v["prompt"])]


def _music(v: dict[str, Any]) -> _Summary:
    parts = [_count("説明", v["description"]), _count("歌詞", v["lyrics"])]
    return "song", f"楽曲「{shorten(v['description'])}」", "楽曲", parts


def _score(v: dict[str, Any]) -> _Summary:
    name = v["source"].name
    return "transcribe", f"採譜「{name}」", "採譜", [name]


_SUMMARIES = {
    "chat": _chat,
    "tts": _tts,
    "image_new": _image_new,
    "image_edit": _image_edit,
    "music": _music,
    "score": _score,
}


def _form_for(service: str, params: dict[str, Any]) -> Form:
    if service != "image":
        return FORMS[service]
    mode = params.get("mode")
    if mode not in ("new", "edit"):
        raise InvalidInput("「作り方」で、「新規生成」か「手元の画像を編集」を選んでください。", "mode")
    return FORMS[f"image_{mode}"]


def parse_job(service: str, params: Any) -> JobRequest:
    if service not in {form.service for form in FORMS.values()}:
        raise InvalidInput("用途の指定が正しくありません。")
    if not isinstance(params, dict):
        raise InvalidInput("入力内容の形式が正しくありません。")
    form = _form_for(service, params)
    return _request(form, form.read(params))


def parse_live_chat(params: Any, attached: Callable[[list[str]], list[Any]]) -> JobRequest:
    """実モデル用の会話。`attached` は、受付番号から、検査済みの画像を選んだ順に取り出す。"""
    if not isinstance(params, dict):
        raise InvalidInput("入力内容の形式が正しくありません。")
    values = CHAT_LIVE.read(params)
    values["images"] = attached(values["images"])
    return _request(CHAT_LIVE, values)


def _request(form: Form, values: dict[str, Any]) -> JobRequest:
    kind, title, heading, parts = _SUMMARIES[form.id](values)
    settings = form.lines(values)
    changed = sum(line.changed for line in settings)
    if changed:
        parts.append(f"詳細設定の変更 {changed}件")
    return JobRequest(
        form.service, kind, title, f"{heading}（{'、'.join(parts)}）", values, settings
    )
