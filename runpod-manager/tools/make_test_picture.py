"""実機で画像認識を確かめるための、答えを推測できない図を作る。

    python -m tools.make_test_picture

`dist/image-test/` に、図（図.png）と、その答え（答え.txt）を書く。中身は、作るたびに変わる。
図の名前や質問文からは、答えが分からない。描画には手元のChromeを使い、外部には接続しない。
"""

import random
from dataclasses import dataclass
from pathlib import Path

from tests.e2e.cdp import Chrome

from .make_demo_data import draw

FOLDER = Path(__file__).resolve().parents[1] / "dist" / "image-test"
WIDTH, HEIGHT = 1200, 900
COLUMNS, ROWS, CELL = 5, 3, 210

COLORS = {"赤い": "#d62828", "青い": "#1d4ed8", "緑の": "#15803d", "黄色い": "#f2b705", "紫の": "#7e22ce"}
SHAPES = {
    "丸": '<circle r="62"/>',
    "三角": '<path d="M0,-66 L68,54 L-68,54 Z"/>',
    "四角": '<rect x="-56" y="-56" width="112" height="112"/>',
    "星": '<path d="M0,-72 L17,-23 L68,-22 L27,9 L42,58 L0,28 L-42,58 L-27,9 L-68,-22 L-17,-23 Z"/>',
}
WORDS = ("ほたる", "すずらん", "かざぐるま", "こもれび", "つばめ", "みずうみ", "あまやどり", "くじら", "ひまわり", "ゆきだるま")


@dataclass(frozen=True)
class Picture:
    # 「赤い丸」のような呼び名と、その数
    counts: dict[tuple[str, str], int]
    text: str
    svg: str

    @property
    def answer(self) -> str:
        rows = [f"{color}{shape} {count}個" for (color, shape), count in self.counts.items()]
        (color, shape), _ = max(self.counts.items(), key=lambda item: item[1])
        return "\n".join((
            "図.png の答え。AIには送らない。",
            "",
            f"形と色と個数　{'、'.join(rows)}（合わせて {sum(self.counts.values())}個）",
            f"書かれた文字　{self.text}",
            "",
            "質問の例",
            "1　この図にある形を、種類と色ごとに数えてください。書かれている文字も、そのまま書き出してください。",
            f"2　いちばん多い形はどれですか。（答え　{color}{shape}）",
            "",
        ))  # fmt: skip


def make(chance: random.Random) -> Picture:
    """形と色の組を3種類、それぞれ違う数だけ並べ、短い日本語と番号を添える。"""
    kinds = list(zip(chance.sample(sorted(COLORS), 3), chance.sample(sorted(SHAPES), 3), strict=True))
    counts = dict(zip(kinds, chance.sample(range(1, 7), 3), strict=True))
    places = chance.sample(range(COLUMNS * ROWS), sum(counts.values()))
    text = f"{chance.choice(WORDS)} {chance.randint(10, 99)}"
    drawn, used = [], iter(places)
    for (color, shape), count in counts.items():
        for _ in range(count):
            row, column = divmod(next(used), COLUMNS)
            x = (WIDTH - COLUMNS * CELL) / 2 + (column + 0.5) * CELL + chance.randint(-18, 18)
            y = 20 + (row + 0.5) * CELL + chance.randint(-14, 14)
            drawn.append(f'<g transform="translate({x:.0f},{y:.0f})" fill="{COLORS[color]}">{SHAPES[shape]}</g>')
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#fff"/>{"".join(drawn)}'
        f'<text x="{WIDTH / 2}" y="820" font-size="120" font-weight="700" fill="#111" text-anchor="middle"'
        f" font-family=\"'BIZ UDPGothic','Yu Gothic UI',sans-serif\">{text}</text></svg>"
    )
    return Picture(counts, text, svg)


def main() -> None:
    picture = make(random.SystemRandom())
    FOLDER.mkdir(parents=True, exist_ok=True)
    with Chrome() as chrome:
        draw(chrome, FOLDER / "図.png", picture.svg, WIDTH, HEIGHT)
    (FOLDER / "答え.txt").write_text(picture.answer, encoding="utf-8")
    print(f"作りました： {FOLDER}")
    print("  図.png    管理画面の会話に添付する")
    print("  答え.txt  返答と見比べる。AIには送らない")


if __name__ == "__main__":
    main()
