"""実モデル用の画面から呼べる操作の一覧。

どの操作にも、この起動の識別番号（instance）を求める。前の起動やデモで開いたままの画面から届いた
操作は、行わずに断る。デモの操作、Podの停止、予約、自動停止、ファイルの操作は、ここにはない。
"""

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..backend.gemma.client import NoAnswer, Refused
from ..backend.gemma.config import ALIAS
from ..backend.gemma.conversation import Turn, build_request
from ..backend.gemma.engine import Plan
from ..backend.gemma.images import check_image
from ..core.catalog import SPECS
from ..core.context import ContextUse
from ..core.failures import STOP_POD_YOURSELF
from ..core.fields import MAX_FILE_NAME
from ..core.forms import LIVE_FORMS, InvalidInput, JobRequest, parse_live_chat
from ..core.limits import CONTEXT_TOKENS, IMAGES, MIB
from ..core.manager import NO_POD_CONTROL, CommandError, Outcome, fingerprint
from ..core.view import static_info
from ..live.attachments import Owner
from ..live.runtime import GemmaRuntime
from .appearance import Appearance
from .base import BaseApi, explained
from .payload import Payload, choice, flag, only, text, whole_number

_CHAT = "chat"
_ID = 64
# 数えている間に会話が進んだとき、数え直す回数
_TRIES = 3

_NOT_HERE = "実モデル用の画面では行わない操作です。"
# デモにはあるが、ここでは行わない操作。名前の先頭で見分ける
_UNAVAILABLE = {
    "demo": "実モデル用の画面では、デモの操作は行いません。",
    "pod": NO_POD_CONTROL,
    "idle": NO_POD_CONTROL,
    "settings": NO_POD_CONTROL,
    "activity": _NOT_HERE,
    "files": _NOT_HERE,
    "monitor": _NOT_HERE,
    "reservation": _NOT_HERE,
}

# 最初のページから、デモの表示を外す
_PAGE = (
    ('<html lang="ja"', '<html lang="ja" data-mode="gemma"'),
    ("（デモ）</title>", "</title>"),
    ("（デモ・実機未接続）</noscript>", "</noscript>"),
)


@dataclass(frozen=True)
class _Ask:
    """届いた質問。"""

    owner: Owner
    content: str
    request: JobRequest


# 画面に出せない文字の種類：制御文字、片方だけのサロゲート、行と段落の区切り
_UNSHOWN = ("Cc", "Cs", "Zl", "Zp")


def _label(raw: Any) -> str:
    """画像の名前。見せるためだけに使い、ファイルを開くことはないので、断らずに表示できる形へ整える。"""
    if not isinstance(raw, str):
        raise InvalidInput("name の指定が正しくありません。")
    shown = "".join(c for c in raw if unicodedata.category(c) not in _UNSHOWN)
    return shown[:MAX_FILE_NAME].strip() or "名前のない画像"


class GemmaApi(BaseApi):
    RESTARTED = "管理画面が起動し直されたため"

    def __init__(self, runtime: GemmaRuntime, appearance: Appearance | None = None) -> None:
        super().__init__(runtime, appearance)
        self.runtime: GemmaRuntime = runtime
        self._commands = {
            "ai/start": self._ai_start,
            "ai/end": self._ai_end,
            "ai/recover": self._ai_recover,
            "jobs/submit": self._not_this_way,
            "jobs/cancel": self._job_cancel,
            "chat/new": self._chat_new,
            "chat/attachments/discard": self._discard,
            "appearance": self._appearance,
        }

    # --- 読み取り -----------------------------------------------------

    def meta(self) -> Payload:
        return {
            **super().meta(),
            **static_info(LIVE_FORMS),
            "stop_notice": STOP_POD_YOURSELF,
        }

    def page(self, data: bytes) -> bytes:
        page = super().page(data).decode("utf-8")
        for mark, chosen in _PAGE:
            if mark not in page:
                raise ValueError(f"index.html に目印がありません：{mark}")
            page = page.replace(mark, chosen, 1)
        return page.encode("utf-8")

    def _state(self) -> Payload:
        # 試験用の推論サーバーを使っているときは、画面に「模擬試験」と出す
        return {**super()._state(), "rehearsal": self.runtime.rehearsal}

    # --- 操作 ---------------------------------------------------------

    def command(self, name: str, payload: Any) -> Payload:
        area = name.partition("/")[0]
        if name not in self._commands and area in _UNAVAILABLE:
            raise CommandError("NOT_AVAILABLE", _UNAVAILABLE[area])
        if name == "jobs/submit" and isinstance(payload, dict):
            return self._submit(payload)
        return super().command(name, payload)

    def _perform(self, name: str, payload: Payload) -> Outcome:
        self._same_instance(payload)
        return super()._perform(name, {k: v for k, v in payload.items() if k != "instance"})

    def _ai_start(self, p: Payload) -> Outcome:
        only(p, "service")
        return self.manager.start_ai(choice(p, "service", SPECS))

    def _ai_end(self, p: Payload) -> Outcome:
        """処理中のときは、中断してよいと確かめた印（interrupt）があるときだけ終える。"""
        only(p, "service", "interrupt")
        return self.manager.end_ai(
            choice(p, "service", SPECS),
            interrupt=flag(p, "interrupt") if "interrupt" in p else False,
        )

    def _ai_recover(self, p: Payload) -> Outcome:
        only(p, "action")
        return self.manager.recover_ai(choice(p, "action", ("retry", "release")))

    def _job_cancel(self, p: Payload) -> Outcome:
        only(p, "job")
        return self.manager.cancel_job(text(p, "job", _ID))

    def _not_this_way(self, p: Payload) -> Outcome:
        """質問は、トークン数を数える間に状態を止めないよう、`_submit` で受け付ける。"""
        raise InvalidInput("送信内容の形式が正しくありません。")

    # --- 会話 ---------------------------------------------------------

    def _chat_new(self, p: Payload) -> Outcome:
        """いまの会話の履歴と画像を手放す。画面に出ていた会話と違えば、何もしない。"""
        only(p, "conversation")
        engine = self.runtime.backend.engine
        if text(p, "conversation", _ID) != engine.conversation:
            return Outcome("already", "すでに新しい会話が始まっています。")
        if self.manager.active_jobs(_CHAT) or not engine.new_conversation():
            raise CommandError(
                "BUSY", "返答を生成しています。終わるのを待つか、中断してから始めてください。"
            )
        return Outcome("accepted", "新しい会話を始めました。")

    def _submit(self, p: Payload) -> Payload:
        """質問を受け付ける。推論サーバーに数えてもらう間は、状態を止めない。"""
        for _ in range(_TRIES):
            with self._working():
                ask = self._read(p)
                if isinstance(ask, Outcome):
                    return self._answer(ask)
                plan = self.runtime.backend.engine.plan()
            use = self._count(ask.request, plan)
            with self._working():
                # 数えている間に、同じ依頼の再送が先に受け付けられたかもしれない
                again = self._read(p)
                if isinstance(again, Outcome):
                    return self._answer(again)
                if self.runtime.backend.engine.plan() != plan:
                    continue
                use.check()
                outcome = self.manager.add_job(ask.request, ask.owner.request, ask.content)
                self.runtime.attachments.hand_over(ask.owner)
                return self._answer(outcome)
        raise CommandError("BUSY", "会話が進んでいる途中のため、受け付けられませんでした。もう一度送ってください。")

    def _read(self, p: Payload) -> _Ask | Outcome:
        """届いた質問を確かめる。受付済みの再送なら、その結果を返す。"""
        self._same_instance(p)
        only(p, "instance", "session", "conversation", "request_id", "service", "params")
        owner = Owner(text(p, "session", _ID), text(p, "request_id", _ID))
        service, params = choice(p, "service", SPECS), p.get("params")
        if not isinstance(params, dict):
            raise InvalidInput("入力内容の形式が正しくありません。")
        attachments = self.runtime.attachments
        refs = params.get("images")
        known = isinstance(refs, list) and all(isinstance(ref, str) for ref in refs)
        content = fingerprint(
            service,
            {key: value for key, value in params.items() if key != "images"},
            attachments.digests(owner, refs) if known else None,
        )
        if accepted := self.manager.accepted(owner.request, content):
            # 再送のために、もう一度届いた画像は要らない
            attachments.hand_over(owner)
            return accepted
        self.manager.check_job(service)
        if text(p, "conversation", _ID) != self.runtime.backend.engine.conversation:
            raise CommandError(
                "CONVERSATION_CHANGED",
                "別の画面で「新しい会話」が始まったため、送っていません。"
                "いまの会話を確認して、よければもう一度送ってください。",
            )
        return _Ask(owner, content, parse_live_chat(params, lambda r: attachments.find(owner, r)))

    def _count(self, request: JobRequest, plan: Plan) -> ContextUse:
        """使う量を、推論サーバーに数えてもらう。見積もりで受け付けることはしない。"""
        client = self.runtime.backend.server.client()
        values, turns, waiting = request.params, plan.turns, 0
        if plan.ahead is not None:
            # 生成中の返答は、まだ長さが決まらない。質問だけを数え、返答は上限まで使うものとする
            question, waiting = plan.ahead
            turns = (*turns, Turn(question, ""))
        images = len(values["images"]) + sum(len(turn.question.images) for turn in turns)
        try:
            if client is None:
                raise NoAnswer
            body = build_request(ALIAS, values, turns)
            used = client.count_tokens(body, self.runtime.backend.config.waits.count)
        except Refused:
            raise CommandError(
                "NOT_READABLE",
                "推論サーバーが、この内容を読み取れませんでした。"
                + ("画像が壊れている可能性があります。別の画像で試してください。" if images else "")
                + "入力は残っています。",
                field="images" if values["images"] else None,
            ) from None
        except NoAnswer:
            raise CommandError(
                "COUNT_FAILED",
                "文脈枠に収まるかを確かめられなかったため、送っていません。入力は残っています。"
                "AIの状態を確かめて、もう一度送ってください。",
            ) from None
        return ContextUse(
            CONTEXT_TOKENS, used, values["max_tokens"], waiting, images=images, turns=len(turns)
        )

    # --- 添付画像 -------------------------------------------------------

    def attach(self, about: Payload, size: int, read: Callable[[int], bytes]) -> Payload:
        """画像を1枚受け取り、質問に添えるための受付番号を返す。

        `about` は画像の説明、`read` は本文を決めた長さだけ読む口。検査に通らないものは残さない。
        """
        with self._working():
            self._same_instance(about)
            only(about, "instance", "session", "request_id", "position", "name")
            owner = Owner(text(about, "session", _ID), text(about, "request_id", _ID))
            name = _label(about.get("name"))
            position = whole_number(about, "position")
            if not 0 <= position < IMAGES.count:
                raise InvalidInput(f"画像は{IMAGES.count}枚までです。", "images")
            self.manager.check_job(_CHAT)
        if size < 1:
            raise CommandError("INVALID_INPUT", f"「{name}」は空です。", status=400, field="images")
        if size > IMAGES.file_bytes:
            raise CommandError(
                "TOO_LARGE",
                f"「{name}」を使えません。1枚の上限（{IMAGES.file_bytes // MIB} MiB）を超えています。",
                status=413,
                field="images",
            )
        attachments = self.runtime.attachments
        with attachments.room_for(size), explained():
            data = read(size)
            if len(data) != size:
                raise CommandError("BAD_REQUEST", "画像を最後まで受け取れませんでした。", status=400)
            image = check_image(name, data, IMAGES)
            ref = attachments.add(owner, position, image)
        return {
            "id": ref,
            "size": image.size,
            "width": image.width,
            "height": image.height,
            "turned": image.turned,
        }

    def _discard(self, p: Payload) -> Outcome:
        """送るのをやめた画像を捨てる。"""
        only(p, "session", "request_id")
        owner = Owner(text(p, "session", _ID), text(p, "request_id", _ID))
        return Outcome("accepted", "", {"discarded": self.runtime.attachments.discard(owner)})
