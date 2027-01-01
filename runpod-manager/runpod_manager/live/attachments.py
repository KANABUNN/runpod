"""送信前の画像の一時保管。メモリーにだけ持ち、ファイルには書かない。

画像は、質問より先に1枚ずつ届く。検査を終えたものに推測できない受付番号を付け、番号だけを質問に
渡してもらう。番号が使えるのは、画像を送った画面（session）の、同じ送信（request）だけ。
同じ送信をやり直したときは、同じ画像なら同じ番号を返す。

受け付けた質問の画像は会話の側が持ち、ここには「どの画像だったか」だけを残す。再送が届いたときに、
同じ内容かを比べるために使う。
"""

import secrets
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from ..backend.gemma.images import Image
from ..core.limits import MIB, ImageLimits
from ..core.manager import CommandError

# 受け付けた質問の画像について、覚えておく数
_REMEMBERED = 2000


@dataclass(frozen=True)
class Owner:
    """画像を送った画面と、その送信。"""

    session: str
    request: str


@dataclass
class _Entry:
    owner: Owner
    position: int
    image: Image
    until: float


class AttachmentStore:
    def __init__(
        self, limits: ImageLimits, now: Callable[[], float], used_bytes: Callable[[], int]
    ) -> None:
        """`used_bytes` は、会話と処理中の質問が持っている画像の合計。"""
        self._limits = limits
        self._now = now
        self._used_bytes = used_bytes
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        # 受け付けた質問の受付番号と、画像を見分ける値（中身は持たない）
        self._digests: dict[str, tuple[Owner, tuple[str, str, int]]] = {}
        self._arriving = 0

    @property
    def held_bytes(self) -> int:
        """送信前の画像と、受け取っている途中の画像の合計。"""
        with self._lock:
            return self._held()

    def _held(self) -> int:
        return self._arriving + sum(entry.image.size for entry in self._entries.values())

    # --- 受け取り -------------------------------------------------------

    @contextmanager
    def room_for(self, size: int) -> Iterator[None]:
        """受け取る前に場所を取る。一度にたくさん届いても、合計の上限を超えない。"""
        with self._lock:
            self._sweep()
            if self._held() + self._used_bytes() + size > self._limits.held_bytes:
                raise CommandError(
                    "IMAGES_FULL",
                    f"一時保管できる画像の合計（{self._limits.held_bytes // MIB} MiB）を超えるため、"
                    "受け取れません。「新しい会話」を始めると、いまの会話で使っている画像の分が空きます。",
                    field="images",
                )
            self._arriving += size
        try:
            yield
        finally:
            with self._lock:
                self._arriving -= size

    def add(self, owner: Owner, position: int, image: Image) -> str:
        """検査を終えた画像を預かり、受付番号を返す。"""
        with self._lock:
            self._sweep()
            mine = {ref: e for ref, e in self._entries.items() if e.owner == owner}
            for ref, entry in mine.items():
                if entry.position != position:
                    continue
                if (entry.image.sha256, entry.image.name) != (image.sha256, image.name):
                    raise CommandError(
                        "REQUEST_CHANGED",
                        "同じ受付番号で、違う画像が届いたため、受け付けませんでした。画像を選び直してください。",
                        field="images",
                    )
                entry.until = self._now() + self._limits.keep_seconds
                return ref
            self._check_total([*(entry.image for entry in mine.values()), image])
            ref = secrets.token_urlsafe(32)
            self._entries[ref] = _Entry(
                owner, position, image, self._now() + self._limits.keep_seconds
            )
            return ref

    def _check_total(self, images: Sequence[Image]) -> None:
        limits = self._limits
        if len(images) > limits.count:
            raise CommandError("TOO_MANY", f"画像は{limits.count}枚までです。", field="images")
        if sum(image.size for image in images) > limits.request_bytes:
            raise CommandError(
                "TOO_LARGE",
                f"画像の合計が上限（{limits.request_bytes // MIB} MiB）を超えています。枚数を減らしてください。",
                field="images",
            )
        if sum(image.pixels for image in images) > limits.request_pixels:
            raise CommandError(
                "TOO_LARGE",
                f"画像の合計が上限（{limits.request_pixels // 10_000:,}万画素）を超えています。"
                "枚数を減らすか、小さい画像にしてください。",
                field="images",
            )

    # --- 質問からの参照 --------------------------------------------------

    def find(self, owner: Owner, refs: Sequence[str]) -> list[Image]:
        """受付番号の画像を、渡された順に返す。期限切れや、別の画面・別の送信の番号では渡さない。"""
        with self._lock:
            self._sweep()
            found = [self._entries.get(ref) for ref in refs]
        if any(entry is None or entry.owner != owner for entry in found):
            raise CommandError(
                "ATTACHMENT_GONE",
                "添付画像の受付番号が使えません。時間が経ったか、別の画面で選んだ画像です。"
                "もう一度送信すると、画像を送り直します。",
                field="images",
            )
        images = [entry.image for entry in found if entry is not None]
        self._check_total(images)
        return images

    def digests(self, owner: Owner, refs: Sequence[str]) -> list[tuple[str, str, int]] | None:
        """同じ内容かを比べるための値。受け付け終えた質問の番号にも答える。分からなければ None。"""
        with self._lock:
            rows = []
            for ref in refs:
                if (entry := self._entries.get(ref)) and entry.owner == owner:
                    rows.append(_digest(entry.image))
                elif (used := self._digests.get(ref)) and used[0] == owner:
                    rows.append(used[1])
                else:
                    return None
            return rows

    def hand_over(self, owner: Owner) -> None:
        """質問を受け付けた。画像は会話の側が持つので、ここからは放す。"""
        with self._lock:
            for ref in [ref for ref, e in self._entries.items() if e.owner == owner]:
                self._digests[ref] = (owner, _digest(self._entries.pop(ref).image))
            while len(self._digests) > _REMEMBERED:
                self._digests.pop(next(iter(self._digests)))

    # --- 片付け ---------------------------------------------------------

    def discard(self, owner: Owner) -> int:
        """送るのをやめた画像を捨て、枚数を返す。"""
        with self._lock:
            mine = [ref for ref, e in self._entries.items() if e.owner == owner]
            for ref in mine:
                del self._entries[ref]
            return len(mine)

    def sweep(self) -> None:
        with self._lock:
            self._sweep()

    def _sweep(self) -> None:
        now = self._now()
        for ref in [ref for ref, e in self._entries.items() if e.until <= now]:
            del self._entries[ref]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._digests.clear()


def _digest(image: Image) -> tuple[str, str, int]:
    return (image.sha256, image.name, image.size)
