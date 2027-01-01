"""会話の処理。返答の生成は1件ずつ行い、待たせるのは次の1件まで。

返答を受け取るのは専用の流れ（chat-worker）で、画面の要求や状態の読み取りを待たせない。
中断や失敗の後は、推論サーバーの処理が止まったことを確かめてから、次を始める。
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import count
from typing import Any

from ...core.forms import JobRequest, SettingLine
from ...core.limits import CONTEXT_TOKENS
from ..base import JobReading, JobStatus
from .client import Client, NoAnswer, Refused, ReplyStream
from .config import ALIAS, Waits
from .conversation import Conversation, Question, Turn, build_request, image_bytes, question_of
from .gpu import GpuMeter
from .images import Image
from .sse import Reply, Unreadable
from .supervisor import Supervisor

_TAKE = 0.25
_ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)
_CUT_NOTE = (
    "「返答の長さの上限」に達したため、途中までの返答です。続きが要る場合は「続けて」と送ってください。"
)


@dataclass
class _Job:
    id: str
    service: str
    title: str
    log_label: str
    settings: tuple[SettingLine, ...]
    created_at: datetime
    text: str
    # 画面に出す、添付の名前と大きさ
    attachments: list[dict[str, Any]]
    # 推論サーバーへ渡す内容。終わったら手放す
    values: dict[str, Any] | None
    # 先の返答を待ってから始まるか
    behind: bool
    status: JobStatus = JobStatus.QUEUED
    stopping: bool = False
    reply: str = ""
    replied_at: datetime | None = None
    finished_at: datetime | None = None
    code: str | None = None
    raw: str | None = None
    note: str | None = None
    report: str | None = None
    stream: ReplyStream | None = None


@dataclass(frozen=True)
class Plan:
    """次の質問を、いま送るとしたら、どの会話に続くか。"""

    conversation: str
    turns: tuple[Turn, ...]
    # 生成中の質問と、その返答の上限
    ahead: tuple[Question, int] | None


@dataclass
class _Outcome:
    status: JobStatus
    code: str | None = None
    raw: str | None = None
    note: str | None = None


@dataclass
class _Clocking:
    """返答にかかった時間。"""

    started: float = field(default_factory=time.monotonic)
    first: float | None = None
    last: float = field(default_factory=time.monotonic)

    def grew(self) -> None:
        self.last = time.monotonic()
        if self.first is None:
            self.first = self.last


class Engine:
    def __init__(
        self,
        server: Supervisor,
        meter: GpuMeter,
        waits: Waits,
        wall_now: Callable[[], datetime],
    ) -> None:
        self._server = server
        self._meter = meter
        self._waits = waits
        self._wall_now = wall_now
        self._changed = threading.Condition()
        self._numbers = count(1)
        self._jobs: list[_Job] = []
        self._conversation = Conversation()
        # 直前の返答までで使った量（トークン）
        self._used: int | None = None
        self._closed = False
        self._worker = threading.Thread(target=self._work, name="chat-worker", daemon=True)
        self._worker.start()

    # --- 頼む（すぐに戻る） ---------------------------------------------

    def submit(self, request: JobRequest) -> str:
        values = request.params
        with self._changed:
            behind = any(job.status in _ACTIVE for job in self._jobs)
            job = _Job(
                id=f"job-{next(self._numbers)}",
                service=request.service,
                title=request.title,
                log_label=request.log_label,
                settings=request.settings,
                created_at=self._wall_now(),
                text=values["message"],
                attachments=[_describe(image) for image in values["images"]],
                values=values,
                behind=behind,
                # 待つものがなければ、受け付けた時点で「生成中」とする
                status=JobStatus.QUEUED if behind else JobStatus.RUNNING,
            )
            self._jobs.append(job)
            self._changed.notify_all()
            return job.id

    def cancel(self, job_id: str) -> None:
        """待っていれば取り消す。生成中なら中断を頼み、止まったことは別に確かめる。"""
        with self._changed:
            job = next((job for job in self._jobs if job.id == job_id), None)
            if job is None:
                return
            if job.status is JobStatus.QUEUED:
                self._end(job, _Outcome(JobStatus.CANCELLED))
            elif job.status is JobStatus.RUNNING and not job.stopping:
                job.stopping = True
                if job.stream is not None:
                    job.stream.abort()

    def new_conversation(self) -> bool:
        """会話と画像を手放して、新しく始める。処理中なら何もしない。"""
        with self._changed:
            if any(job.status in _ACTIVE for job in self._jobs):
                return False
            self._jobs.clear()
            self._conversation = Conversation()
            self._used = None
            return True

    def close(self) -> None:
        with self._changed:
            self._closed = True
            for job in self._jobs:
                if job.status in _ACTIVE:
                    job.stopping = True
                    if job.stream is not None:
                        job.stream.abort()
            self._changed.notify_all()

    # --- 読み取り -------------------------------------------------------

    @property
    def conversation(self) -> str:
        return self._conversation.id

    def plan(self) -> Plan:
        with self._changed:
            ahead = next((job for job in self._jobs if job.status is JobStatus.RUNNING), None)
            following = None
            if ahead is not None and ahead.values is not None:
                following = (question_of(ahead.values), ahead.values["max_tokens"])
            return Plan(self._conversation.id, tuple(self._conversation.turns), following)

    def image_bytes(self) -> int:
        """会話と、処理中の質問が持っている画像の合計。"""
        with self._changed:
            waiting = [i for job in self._jobs if job.values for i in job.values["images"]]
            return image_bytes([*self._conversation.images, *waiting])

    def snapshot(self) -> tuple[tuple[JobReading, ...], dict[str, Any]]:
        """処理の一覧と、会話の画面に出す内容。間に生成が進んで食い違わないよう、同時に読む。"""
        with self._changed:
            return self.jobs(), self.workspace()

    def jobs(self) -> tuple[JobReading, ...]:
        with self._changed:
            return tuple(
                JobReading(
                    id=job.id,
                    service=job.service,
                    title=job.title,
                    log_label=job.log_label,
                    status=job.status,
                    # 返答の長さは前もって分からないので、進み具合は数字にしない
                    progress=0.0 if job.status in _ACTIVE else 1.0,
                    created_at=job.created_at,
                    finished_at=job.finished_at,
                    code=job.code,
                    raw=job.raw,
                    settings=job.settings,
                    note=job.note,
                    stopping=job.stopping,
                    report=job.report,
                )
                for job in self._jobs
            )

    def workspace(self) -> dict[str, Any]:
        """会話の画面に出す内容。"""
        with self._changed:
            images = self._conversation.images
            return {
                "messages": [message for job in self._jobs for message in _messages(job)],
                "conversation": self._conversation.id,
                "context": {"window": CONTEXT_TOKENS, "used": self._used},
                "images": {"count": len(images), "bytes": image_bytes(images)},
            }

    # --- 進める --------------------------------------------------------

    def _work(self) -> None:
        while True:
            with self._changed:
                while not self._closed and (job := self._next()) is None:
                    self._changed.wait()
                if self._closed:
                    return
                job.status = JobStatus.RUNNING
            try:
                outcome = self._reply(job)
            except Exception as error:
                # 内容が入ることのある説明文は残さず、種類だけを記録する
                outcome = _Outcome(JobStatus.FAILED, "REPLY_UNREADABLE", type(error).__name__)
            with self._changed:
                self._end(job, outcome)

    def _next(self) -> _Job | None:
        """次に返答を受け取る処理。前の処理は終えてから来るので、残っているのは、まだ頼んでいないもの。"""
        return next((job for job in self._jobs if job.status in _ACTIVE), None)

    def _end(self, job: _Job, outcome: _Outcome) -> None:
        """終わらせる。続きの会話に使うのは、最後まで受け取れた返答だけ。"""
        job.status, job.code, job.raw = outcome.status, outcome.code, outcome.raw
        job.note = outcome.note
        job.finished_at = self._wall_now()
        if outcome.status is JobStatus.DONE and job.values is not None:
            self._conversation.turns.append(Turn(question_of(job.values), job.reply))
        job.stopping, job.stream, job.values = False, None, None

    def _reply(self, job: _Job) -> _Outcome:
        client = self._server.client()
        if client is None or job.values is None:
            return _Outcome(JobStatus.FAILED, "SERVER_GONE")
        with self._changed:
            turns = tuple(self._conversation.turns)
        body = build_request(ALIAS, job.values, turns)
        if job.behind:
            # 先の返答が会話に加わったので、数え直す
            try:
                used = client.count_tokens(body, self._waits.count)
            except (NoAnswer, Refused):
                return _Outcome(JobStatus.FAILED, self._gone_or("REPLY_REFUSED"))
            if used + job.values["max_tokens"] > CONTEXT_TOKENS:
                return _Outcome(JobStatus.FAILED, "CONTEXT_FULL")
        if job.stopping:
            return _Outcome(JobStatus.INTERRUPTED)  # まだ何も頼んでいない
        reply, clocking = Reply(), _Clocking()
        self._meter.watch_peak()
        outcome = self._receive(job, client, body, reply, clocking)
        peak = self._meter.peak()
        if outcome.status is not JobStatus.DONE:
            outcome = self._settle(job, client, outcome)
        with self._changed:
            job.report = _report(reply, clocking, peak)
            if outcome.status is JobStatus.DONE:
                used = reply.usage
                self._used = int(used.get("prompt_tokens", 0) + used.get("completion_tokens", 0)) or None
        return outcome

    def _receive(
        self, job: _Job, client: Client, body: dict[str, Any], reply: Reply, clocking: _Clocking
    ) -> _Outcome:
        """返答を最後まで受け取る。途中で止めるときは、接続を切る。"""
        stream = client.reply(body)
        with self._changed:
            job.stream = stream
            if job.stopping:
                stream.abort()
        failed = JobStatus.FAILED
        try:
            while not (reply.ended or reply.error):
                if job.stopping:
                    return _Outcome(JobStatus.INTERRUPTED)
                chunk = stream.take(_TAKE)
                if chunk is None:
                    break
                if chunk and reply.feed(chunk):
                    clocking.grew()
                    with self._changed:
                        job.reply = reply.text
                        job.replied_at = job.replied_at or self._wall_now()
                limit = self._waits.first if clocking.first is None else self._waits.silence
                if time.monotonic() - clocking.last > limit:
                    return _Outcome(failed, "REPLY_SILENT")
        except Refused as refused:
            return _Outcome(failed, "REPLY_REFUSED", str(refused))
        except NoAnswer:
            return _Outcome(JobStatus.INTERRUPTED if job.stopping else failed, "REPLY_CUT")
        except Unreadable:
            return _Outcome(failed, "REPLY_UNREADABLE")
        finally:
            stream.abort()
        return self._judge(job, reply)

    def _judge(self, job: _Job, reply: Reply) -> _Outcome:
        """届いた内容から、正常に終わったのかを見分ける。"""
        failed = JobStatus.FAILED
        if reply.error:
            return _Outcome(failed, "REPLY_ERROR", reply.error)
        if reply.finish is None:
            if job.stopping:
                return _Outcome(JobStatus.INTERRUPTED)
            return _Outcome(failed, "REPLY_UNFINISHED" if reply.ended else "REPLY_CUT")
        if reply.finish not in ("stop", "length"):
            return _Outcome(failed, "REPLY_UNREADABLE", "unexpected finish_reason")
        if not reply.text.strip():
            return _Outcome(failed, "REPLY_EMPTY")
        # 書き終えた知らせは届いている。その後の [DONE] がなくても、文章は欠けていない
        return _Outcome(JobStatus.DONE, note=_CUT_NOTE if reply.finish == "length" else None)

    def _settle(self, job: _Job, client: Client, outcome: _Outcome) -> _Outcome:
        """推論サーバーの処理が止まったことを確かめる。確かめられなければ、次の生成を始めさせない。"""
        with self._changed:
            job.stopping = True
        limit = self._waits.interrupt
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if not self._server.alive:
                # 推論サーバーごと終わった。生成も止まっている
                if outcome.status is JobStatus.INTERRUPTED:
                    return outcome
                return _Outcome(JobStatus.FAILED, "SERVER_GONE")
            try:
                if client.is_idle(self._waits.answer):
                    return outcome
            except (NoAnswer, Refused):
                pass
            time.sleep(self._waits.poll)
        self._server.report_stuck(limit)
        return _Outcome(JobStatus.FAILED, "REPLY_STUCK")

    def _gone_or(self, code: str) -> str:
        return code if self._server.alive else "SERVER_GONE"


def _describe(image: Image) -> dict[str, Any]:
    return {
        "name": image.name,
        "size": image.size,
        "width": image.width,
        "height": image.height,
        "turned": image.turned,
    }


def _messages(job: _Job) -> list[dict[str, Any]]:
    """質問と、その返答。返答は、始まってから現れる。"""
    shared = {"job": job.id}
    question = {
        **shared,
        "id": f"{job.id}-q",
        "role": "user",
        "text": job.text,
        "at": job.created_at,
        "state": job.status.value,
        "attachments": job.attachments,
    }
    if job.status in (JobStatus.QUEUED, JobStatus.CANCELLED):
        return [question]
    state = {JobStatus.RUNNING: "writing", JobStatus.DONE: "done"}.get(job.status, job.status.value)
    answer = {
        **shared,
        "id": f"{job.id}-a",
        "role": "assistant",
        "text": job.reply,
        "at": job.replied_at or job.finished_at or job.created_at,
        "state": state,
        "attachments": [],
    }
    return [question, answer]


def _report(reply: Reply, clocking: _Clocking, peak: int | None) -> str | None:
    """測れた値だけを並べる。本文は入れない。"""
    parts = []
    if clocking.first is not None:
        parts.append(f"最初の文字まで {clocking.first - clocking.started:.1f}秒")
    if speed := reply.timings.get("predicted_per_second"):
        parts.append(f"生成 毎秒 {speed:.1f}トークン")
    if "prompt_tokens" in reply.usage and "completion_tokens" in reply.usage:
        sent, made = reply.usage["prompt_tokens"], reply.usage["completion_tokens"]
        parts.append(f"入力 {sent:,}・返答 {made:,}トークン")
    if peak is not None:
        parts.append(f"VRAMの最大 {peak:,} MiB")
    return f"{'、'.join(parts)}。" if parts else None
