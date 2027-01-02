"""同梱のデモデータ（画像・音声・譜面）を作り直す。普段の起動では使わない。

絵柄も旋律もこのプロジェクトのために作ったもので、AIの生成結果ではない。
画像の描画には手元のChromeを使う： python -m tools.make_demo_data
"""

import json
import math
import struct
import sys
import wave
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.e2e.cdp import Chrome  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "runpod_manager" / "demo_data"
RATE = 22_050

# --- 画像 -------------------------------------------------------------

SCENES = {
    "dusk": {
        "sky": ("#2b2a5a", "#8f4b7c", "#f08a5d", "#ffd59a"),
        "disc": ("#fff1c9", 0.63, 0.44, 0.055),
        "ridges": ("#7d4a78", "#523560", "#2d2247"),
        "water": ("#e58a63", "#4a2f5c"),
        "front": "#17142b",
        "stars": 0,
    },
    "night": {
        "sky": ("#070d24", "#12264d", "#27507d", "#5f8fae"),
        "disc": ("#f4f1dc", 0.26, 0.2, 0.045),
        "ridges": ("#2a4a6d", "#1a3150", "#0f1d36"),
        "water": ("#3a6788", "#0f2140"),
        "front": "#060b1a",
        "stars": 90,
    },
    "day": {
        "sky": ("#3f8fd0", "#79b8e6", "#bfe0f3", "#f3f8f4"),
        "disc": ("#fffdf0", 0.76, 0.18, 0.05),
        "ridges": ("#8fb4c4", "#5c8f86", "#3a6d56"),
        "water": ("#a9d6e6", "#3f86a6"),
        "front": "#1f4434",
        "stars": 0,
    },
    "autumn": {
        "sky": ("#6aa6c8", "#a9cbd6", "#f0e0c4", "#fbeccb"),
        "disc": ("#fff8e4", 0.68, 0.26, 0.05),
        "ridges": ("#b98a6b", "#b5622f", "#8a3b1e"),
        "water": ("#e2c39a", "#7d6a5a"),
        "front": "#4a2013",
        "stars": 0,
    },
}


def ridge(width: int, base: float, height: float, seed: float, bottom: float) -> str:
    points = []
    for step in range(0, 81):
        x = step / 80
        wave_height = (
            0.55 * math.sin(x * 5.1 + seed)
            + 0.3 * math.sin(x * 11.7 + seed * 2.3)
            + 0.15 * abs(math.sin(x * 23 + seed * 1.7))
        )
        points.append(f"{x * width:.1f},{base - height * (0.5 + 0.5 * wave_height):.1f}")
    return f"M0,{bottom:.1f} L" + " L".join(points) + f" L{width},{bottom:.1f} Z"


def tree(x: float, ground: float, size: float, color: str) -> str:
    layers = "".join(
        f"M{x - size * w:.1f},{ground - size * low:.1f} L{x:.1f},{ground - size * high:.1f} "
        f"L{x + size * w:.1f},{ground - size * low:.1f} Z "
        for w, low, high in ((0.38, 0.0, 0.95), (0.29, 0.5, 1.3), (0.2, 0.9, 1.65))
    )
    return f'<path d="{layers}" fill="{color}"/>'


def scene_svg(name: str, width: int, height: int, seed: float, *, label: bool = True) -> str:
    """風景の絵。同梱する見本には、左上に「デモ結果」と入れる。"""
    scene = SCENES[name]
    horizon = height * 0.62
    unit = min(width, height)
    sky = "".join(
        f'<stop offset="{offset}" stop-color="{color}"/>'
        for offset, color in zip((0, 0.42, 0.78, 1), scene["sky"], strict=True)
    )
    color, disc_x, disc_y, disc_size = scene["disc"]
    cx, cy, radius = disc_x * width, disc_y * height, disc_size * (width + height)
    stars = "".join(
        f'<circle cx="{(math.sin(i * 12.9 + seed) * 43758.5) % 1 * width:.1f}" '
        f'cy="{(math.sin(i * 78.2 + seed) * 24634.6) % 1 * horizon * 0.7:.1f}" '
        f'r="{0.7 + (i % 5) * 0.28:.2f}" fill="#fff" opacity="{0.35 + (i % 4) * 0.18:.2f}"/>'
        for i in range(scene["stars"])
    )
    ridges = "".join(
        f'<path d="{ridge(width, horizon - depth * height, rise * height, seed + i * 1.9, horizon)}" '
        f'fill="{fill}"/>'
        for i, (fill, depth, rise) in enumerate(
            zip(scene["ridges"], (0.08, 0.03, -0.01), (0.26, 0.2, 0.12), strict=True)
        )
    )
    glints = "".join(
        f'<rect x="{cx - w * width / 2:.1f}" y="{horizon + height * y:.1f}" '
        f'width="{w * width:.1f}" height="{max(1.5, height * 0.004):.1f}" rx="2" '
        f'fill="{color}" opacity="{opacity}"/>'
        for y, w, opacity in (
            (0.02, 0.1, 0.75), (0.045, 0.16, 0.55), (0.075, 0.09, 0.5),
            (0.105, 0.2, 0.35), (0.14, 0.12, 0.3), (0.18, 0.24, 0.2),
        )
    )
    shore = ridge(width, height * 0.93, height * 0.06, seed + 4, height)
    trees = "".join(
        tree(x * width, height * 0.985, unit * size * 1.12, scene["front"])
        for i, (x, size) in enumerate(
            ((0.04, 0.2), (0.11, 0.27), (0.19, 0.17), (0.85, 0.16), (0.92, 0.24), (0.98, 0.19))
        )
    )
    font = unit * 0.036
    tag = f"""<g transform="translate({unit * 0.035:.1f},{unit * 0.035:.1f})">
<rect width="{font * 5.4:.1f}" height="{font * 2:.1f}" rx="{font * 0.4:.1f}" fill="#0b1220" opacity=".78"/>
<text x="{font * 2.7:.1f}" y="{font * 1.36:.1f}" font-size="{font:.1f}" font-weight="700" fill="#fff"
 text-anchor="middle" font-family="'BIZ UDPGothic','Yu Gothic UI',sans-serif">{escape('デモ結果')}</text></g>"""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">
<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">{sky}</linearGradient>
<linearGradient id="water" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{scene['water'][0]}"/>
<stop offset="1" stop-color="{scene['water'][1]}"/></linearGradient>
<radialGradient id="glow"><stop offset="0" stop-color="{color}" stop-opacity=".55"/>
<stop offset="1" stop-color="{color}" stop-opacity="0"/></radialGradient></defs>
<rect width="{width}" height="{horizon + 1:.1f}" fill="url(#sky)"/>{stars}
<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius * 3.4:.1f}" fill="url(#glow)"/>
<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" fill="{color}"/>
{ridges}<rect y="{horizon:.1f}" width="{width}" height="{height - horizon:.1f}" fill="url(#water)"/>
{glints}<path d="{shore}" fill="{scene['front']}"/>{trees}
{tag if label else ''}</svg>"""


def draw(chrome: Chrome, path: Path, svg: str, width: int, height: int) -> None:
    page = chrome.new_page()
    page.viewport(width, height)
    page.set_content(f"<style>*{{margin:0}}svg{{display:block}}</style>{svg}")
    page.screenshot(path)


def make_images() -> None:
    sizes = {"landscape": (912, 624), "square": (768, 768), "portrait": (624, 912)}
    jobs = [
        (f"{shape}_{number}", scene, *size, seed)
        for shape, size in sizes.items()
        for number, scene, seed in ((1, "dusk", 0.6), (2, "night", 2.4))
    ]
    jobs += [("edited_1", "day", 912, 624, 0.6), ("edited_2", "autumn", 912, 624, 0.6)]
    with Chrome() as chrome:
        for name, scene, width, height, seed in jobs:
            draw(chrome, DATA / "images" / f"{name}.png", scene_svg(scene, width, height, seed), width, height)


# --- 音声 -------------------------------------------------------------


def tone(frequency: float, start: float, length: float, volume: float, samples: list[float]) -> None:
    """倍音を少し足した、減衰する音を重ねる。"""
    first = int(start * RATE)
    for i in range(int(length * RATE)):
        if first + i >= len(samples):
            break
        t = i / RATE
        envelope = min(1.0, t / 0.015) * math.exp(-3.2 * t / length)
        samples[first + i] += volume * envelope * (
            math.sin(2 * math.pi * frequency * t)
            + 0.32 * math.sin(4 * math.pi * frequency * t)
            + 0.12 * math.sin(6 * math.pi * frequency * t)
        )


def write_wav(name: str, samples: list[float]) -> None:
    peak = max(1e-6, max(abs(s) for s in samples))
    data = struct.pack(f"<{len(samples)}h", *(int(s / peak * 24_000) for s in samples))
    with wave.open(str(DATA / "audio" / name), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(data)


def note(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def make_audio() -> None:
    # 読み上げのサンプル。音声ではなく、声の高さの違いが分かる確認音
    for name, base in (("voice_low", 48), ("voice_middle", 60), ("voice_high", 67)):
        samples = [0.0] * int(2.6 * RATE)
        for index, step in enumerate((0, 4, 7, 5, 9, 7, 4, 0)):
            tone(note(base + step), index * 0.27, 0.6, 0.6, samples)
        write_wav(f"{name}.wav", samples)

    songs = {
        "music_1": (((60, 64, 67), (57, 60, 64), (65, 69, 72), (67, 71, 74)), 0.24),
        "music_2": (((57, 60, 64), (53, 57, 60), (60, 64, 67), (55, 59, 62)), 0.3),
    }
    for name, (chords, beat) in songs.items():
        bar = beat * 8
        samples = [0.0] * int((bar * len(chords) + 0.9) * RATE)
        for index, chord in enumerate(chords):
            start = index * bar
            tone(note(chord[0] - 24), start, bar, 0.55, samples)
            for step in range(8):
                pitch = chord[(0, 1, 2, 1)[step % 4]] + (12 if step >= 4 else 0)
                tone(note(pitch), start + step * beat, beat * 2.4, 0.36, samples)
            tone(note(chord[2] + 12), start + beat * 2, beat * 5, 0.3, samples)
        write_wav(f"{name}.wav", samples)


# --- 譜面 -------------------------------------------------------------

# 4分の4拍子・ハ長調の8小節。(音名, オクターブ, 8分音符いくつ分か)
MELODY = (
    (("E", 4, 2), ("G", 4, 2), ("C", 5, 4)),
    (("B", 4, 2), ("A", 4, 2), ("G", 4, 4)),
    (("A", 4, 2), ("C", 5, 2), ("E", 5, 3), ("D", 5, 1)),
    (("D", 5, 8),),
    (("C", 5, 2), ("B", 4, 2), ("A", 4, 4)),
    (("G", 4, 2), ("A", 4, 2), ("E", 4, 4)),
    (("F", 4, 2), ("A", 4, 2), ("G", 4, 2), ("B", 4, 2)),
    (("C", 5, 8),),
)
CHORDS = ("C", "G", "F", "G", "Am", "C", "F", "C")
TYPES = {1: ("eighth", ""), 2: ("quarter", ""), 3: ("quarter", "<dot/>"), 4: ("half", ""), 8: ("whole", "")}


def make_score() -> None:
    measures = []
    for number, (bar, chord) in enumerate(zip(MELODY, CHORDS, strict=True), start=1):
        attributes = (
            "<attributes><divisions>2</divisions><key><fifths>0</fifths></key>"
            "<time><beats>4</beats><beat-type>4</beat-type></time>"
            "<clef><sign>G</sign><line>2</line></clef></attributes>"
            if number == 1
            else ""
        )
        kind = "minor" if chord.endswith("m") else "major"
        harmony = (
            f"<harmony><root><root-step>{chord[0]}</root-step></root><kind>{kind}</kind></harmony>"
        )
        notes = "".join(
            f"<note><pitch><step>{step}</step><octave>{octave}</octave></pitch>"
            f"<duration>{length}</duration><type>{TYPES[length][0]}</type>{TYPES[length][1]}</note>"
            for step, octave, length in bar
        )
        measures.append(f'<measure number="{number}">{attributes}{harmony}{notes}</measure>')
    body = "\n".join(measures)
    (DATA / "score" / "score_01.musicxml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
        '<score-partwise version="4.0"><work><work-title>デモ結果（採譜の見本）</work-title></work>\n'
        '<part-list><score-part id="P1"><part-name>メロディ</part-name></score-part></part-list>\n'
        f'<part id="P1">\n{body}\n</part></score-partwise>\n',
        encoding="utf-8",
        newline="\n",
    )
    preview = {
        "time": "4/4",
        "measures": [
            {
                "chord": chord,
                "notes": [{"step": s, "octave": o, "length": n} for s, o, n in bar],
            }
            for bar, chord in zip(MELODY, CHORDS, strict=True)
        ],
    }
    (DATA / "score" / "score_01.json").write_text(
        json.dumps(preview, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    for folder in ("images", "audio", "score"):
        (DATA / folder).mkdir(parents=True, exist_ok=True)
    make_audio()
    make_score()
    make_images()
    for path in sorted(DATA.rglob("*.*")):
        print(f"{path.stat().st_size:>9,}  {path.relative_to(DATA).as_posix()}")
