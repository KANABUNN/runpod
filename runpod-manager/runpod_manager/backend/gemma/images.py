"""届いた画像の検査。名前や申告された種類は信じず、中身だけで判断する。

受け付けるのはJPEGとPNGだけ。PNGは、全体の検査値（CRC）と、展開した大きさが寸法どおりかを
確かめる。展開は少しずつ行い、寸法から決まる量を超えたらやめるので、小さなファイルに見せかけた
巨大な画像でもメモリーを使い切らない。JPEGは、寸法と、先頭から終わりの印までの並びを確かめる。
絵の部分が壊れているかまでは、ここでは分からない（推論サーバーが読み取れなければ、失敗として伝える）。

画像の終わりの印より後ろに付いた余分なデータは、推論サーバーへ渡さない。
"""

import hashlib
import struct
import zlib
from dataclasses import dataclass, field

from ...core.fields import InvalidInput
from ...core.limits import ImageLimits

_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8\xff"
_BLOCK = 1024 * 1024


@dataclass(frozen=True)
class Image:
    """検査を終えた画像。"""

    name: str
    mime: str
    width: int
    height: int
    # 撮影時の向きの情報があり、そのままでは向きが違って見える
    turned: bool
    sha256: str
    data: bytes = field(repr=False)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def pixels(self) -> int:
        return self.width * self.height


class _Broken(Exception):
    """理由は利用者に伝える文。"""


def check_image(name: str, data: bytes, limits: ImageLimits) -> Image:
    """使ってよい画像なら、余分なデータを除いて返す。使えなければ、理由を `InvalidInput` で伝える。"""
    try:
        if len(data) > limits.file_bytes:
            raise _Broken(f"1枚の上限（{limits.file_bytes // (1024 * 1024)} MiB）を超えています。")
        if data.startswith(_PNG):
            mime, (width, height, end, turned) = "image/png", _png(data, limits)
        elif data.startswith(_JPEG):
            mime, (width, height, end, turned) = "image/jpeg", _jpeg(data, limits)
        else:
            raise _Broken("中身がJPEGでもPNGでもありません。")
    except _Broken as reason:
        raise InvalidInput(f"「{name}」を使えません。{reason}", "images") from None
    except (struct.error, IndexError):
        raise InvalidInput(f"「{name}」を使えません。途中で切れているか、壊れています。", "images") from None
    data = data[:end]
    return Image(name, mime, width, height, turned, hashlib.sha256(data).hexdigest(), data)


def _check_size(width: int, height: int, limits: ImageLimits) -> None:
    if width < 1 or height < 1:
        raise _Broken("縦横の大きさを読み取れません。")
    if width * height > limits.file_pixels or max(width, height) > limits.side:
        raise _Broken(
            f"{width:,} × {height:,} 画素で、1枚の上限"
            f"（{limits.file_pixels // 10_000:,}万画素、1辺 {limits.side:,} 画素）を超えています。"
        )


# --- PNG ---------------------------------------------------------------

# 色の種類ごとの、1画素の値の数と、使えるビット数
_COLORS = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)), 4: (2, (8, 16)), 6: (4, (8, 16))}
# 段階的に表示する形式（Adam7）の、各段階の始まりと間隔（横の始まり、縦の始まり、横の間隔、縦の間隔）
_PASSES = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _png(data: bytes, limits: ImageLimits) -> tuple[int, int, int, bool]:
    view = memoryview(data)
    position, first = len(_PNG), True
    header: tuple[int, int, int, int, int] | None = None
    palette = False
    compressed: list[memoryview] = []
    while True:
        (length, kind) = struct.unpack_from(">I4s", data, position)
        body = view[position + 8 : position + 8 + length]
        (crc,) = struct.unpack_from(">I", data, position + 8 + length)
        if zlib.crc32(body, zlib.crc32(kind)) != crc:
            raise _Broken("壊れています（検査値が一致しません）。")
        position += 12 + length
        if first != (kind == b"IHDR"):
            raise _Broken("壊れています（先頭の情報がありません）。")
        first = False
        if kind == b"IHDR":
            width, height, depth, color, method, filters, interlace = struct.unpack(">IIBBBBB", body)
            if color not in _COLORS or depth not in _COLORS[color][1] or method or filters or interlace > 1:
                raise _Broken("対応していない形式のPNGです。")
            _check_size(width, height, limits)
            header = (width, height, depth, color, interlace)
        elif kind == b"PLTE":
            palette = True
        elif kind == b"IDAT":
            compressed.append(body)
        elif kind == b"IEND":
            break
        elif not kind[0] & 0x20:
            # 大文字で始まる種類は、知らないまま読み飛ばせない
            raise _Broken("対応していない形式のPNGです。")
    assert header is not None
    if header[3] == 3 and not palette:
        raise _Broken("壊れています（色の一覧がありません）。")
    _inflate(compressed, _rows(*header))
    return header[0], header[1], position, False


def _rows(width: int, height: int, depth: int, color: int, interlace: int) -> list[tuple[int, int]]:
    """展開した結果の、（1行のバイト数、行数）。行の先頭には、1バイトの種類が付く。"""
    bits = depth * _COLORS[color][0]
    passes = _PASSES if interlace else ((0, 0, 1, 1),)
    rows = []
    for left, top, across, down in passes:
        columns, lines = -(-(width - left) // across), -(-(height - top) // down)
        if columns > 0 and lines > 0:
            rows.append((1 + -(-columns * bits // 8), lines))
    return rows


def _inflate(parts: list[memoryview], rows: list[tuple[int, int]]) -> None:
    """展開しながら、寸法どおりの量か、各行の種類が正しいかを確かめる。展開したものは残さない。"""
    wanted = sum(row * lines for row, lines in rows)
    # 行の先頭の位置が一定なのは、段階的に表示する形式でないとき
    step = rows[0][0] if len(rows) == 1 else 0
    engine, total = zlib.decompressobj(), 0
    try:
        for part in parts:
            pending: bytes | memoryview = part
            block = bytes(_BLOCK)
            # ちょうど一杯まで出たときは、まだ続きが残っていることがある
            while not engine.eof and (pending or len(block) == _BLOCK):
                block = engine.decompress(pending, _BLOCK)
                pending = engine.unconsumed_tail
                if step and max(block[-total % step :: step], default=0) > 4:
                    raise _Broken("壊れています（行の種類が正しくありません）。")
                total += len(block)
                if total > wanted:
                    raise _Broken("壊れています（展開した大きさが、縦横の大きさと合いません）。")
    except zlib.error:
        raise _Broken("壊れています（展開できません）。") from None
    if total != wanted or not engine.eof:
        raise _Broken("途中で切れているか、壊れています。")


# --- JPEG --------------------------------------------------------------

# 基本、拡張（8ビット）、段階的に表示する形式
_FRAMES = (0xC0, 0xC1, 0xC2)
_OTHER_FRAMES = (0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF)


def _jpeg(data: bytes, limits: ImageLimits) -> tuple[int, int, int, bool]:
    position, seen = 2, set()
    size: tuple[int, int] | None = None
    turned = False
    while True:
        if data[position] != 0xFF:
            raise _Broken("壊れています（区切りの印がありません）。")
        while data[position] == 0xFF:
            position += 1
        marker = data[position]
        position += 1
        if marker == 0xD9:
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        (length,) = struct.unpack_from(">H", data, position)
        body = data[position + 2 : position + length]
        if length < 2 or len(body) != length - 2:
            raise _Broken("途中で切れているか、壊れています。")
        position += length
        seen.add(marker)
        if marker in _FRAMES:
            precision, height, width, colors = struct.unpack_from(">BHHB", body)
            if size or precision != 8 or colors not in (1, 3, 4) or len(body) != 6 + 3 * colors:
                raise _Broken("対応していない形式のJPEGです。")
            _check_size(width, height, limits)
            size = (width, height)
        elif marker in _OTHER_FRAMES:
            raise _Broken("対応していない形式のJPEGです。")
        elif marker == 0xE1 and not turned:
            turned = _is_turned(body)
        elif marker == 0xDA:
            if size is None:
                raise _Broken("壊れています（縦横の大きさがありません）。")
            position = _skip_scan(data, position)
    if size is None or not {0xDA, 0xDB, 0xC4} <= seen:
        raise _Broken("壊れています（絵の部分がありません）。")
    return size[0], size[1], position, turned


def _skip_scan(data: bytes, position: int) -> int:
    """絵の部分を読み飛ばし、次の区切りの印の位置を返す。"""
    while True:
        position = data.find(b"\xff", position)
        if position < 0 or position + 1 >= len(data):
            raise _Broken("途中で切れています。")
        following = data[position + 1]
        # 0x00 は絵の中の 0xFF、0xD0〜0xD7 は途中の区切り
        if following == 0x00 or 0xD0 <= following <= 0xD7:
            position += 2
        elif following == 0xFF:
            position += 1
        else:
            return position


def _is_turned(body: bytes) -> bool:
    """撮影時の向きの情報（Exif）が、回転や反転を求めているか。読み取れなければ False。"""
    if not body.startswith(b"Exif\0\0"):
        return False
    tiff = body[6:]
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return False
    try:
        (start,) = struct.unpack_from(f"{order}I", tiff, 4)
        (count,) = struct.unpack_from(f"{order}H", tiff, start)
        for number in range(min(count, 200)):
            tag, kind, _, value = struct.unpack_from(f"{order}HHIH", tiff, start + 2 + number * 12)
            if tag == 0x0112 and kind == 3:
                return 2 <= value <= 8
    except struct.error:
        pass
    return False
