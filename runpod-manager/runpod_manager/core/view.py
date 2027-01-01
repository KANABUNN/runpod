"""管理ロジックの状態を、画面へ渡すデータに組み立てる。

確認できない値は None または known=False で渡し、ゼロや停止済みに置き換えない。
"""

from datetime import datetime
from typing import Any

from ..backend.base import FileReading, JobStatus, Observation, PodPhase
from .billing import format_usd
from .catalog import CATALOG, AiSpec, ai_name
from .failures import Failure, job_failure
from .forms import FORMS, Form
from .journal import RESULT_LABELS, LogEntry
from .manager import Manager
from .operations import Operation, OpKind
from .states import AI_LABELS, LIVE_AI_LABELS, POD_LABELS, AiState, PodState

RECENT_JOBS = 12
RECENT_EVENTS = 8


def _time(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="milliseconds")


def static_info(forms: dict[str, Form] = FORMS) -> dict[str, Any]:
    """画面の表示中は変わらない情報。"""
    return {"forms": {form.id: form.describe() for form in forms.values()}}


def snapshot(manager: Manager) -> dict[str, Any]:
    obs = manager.obs
    return {
        "now": _time(manager.clock.wall_now()),
        "known": manager.known,
        "pod": _pod(manager),
        "billing": _billing(manager),
        "metrics": _metrics(manager),
        "services": [_service(manager, spec) for spec in CATALOG],
        "current": manager.occupant(),
        "operation": _operation(manager, manager.op),
        "reservation": (
            {
                "source": manager.reservation.source,
                "target": manager.reservation.target,
            }
            if manager.reservation
            else None
        ),
        "failures": [
            _failure(manager, failure)
            for failure in (manager.pod_failure, manager.monitor_failure, manager.ai_failure)
            if failure is not None
        ],
        "jobs": _jobs(obs),
        "queue": {
            "running": sum(j.status is JobStatus.RUNNING for j in obs.jobs),
            "waiting": sum(j.status is JobStatus.QUEUED for j in obs.jobs),
        },
        "transfers": [
            {
                "id": t.id,
                "files": list(t.file_ids),
                "ready": t.ready,
                "progress": round(t.progress, 3),
            }
            for t in obs.transfers
        ],
        "files": [_file(f) for f in obs.files],
        "unsaved": [f.id for f in manager.unsaved_files()],
        "storage": _storage(manager),
        "idle": _idle(manager),
        "settings": _settings(manager),
        "workspace": {
            **obs.workspace,
            "messages": [
                {**message, "at": _time(message["at"])}
                for message in obs.workspace.get("messages", [])
            ],
        },
        "events": [
            log_entry(entry)
            for entry in manager.journal.entries()[:RECENT_EVENTS]
            if entry.notify
        ],
        "log_id": manager.journal.last_id,
    }


def _pod(manager: Manager) -> dict[str, Any]:
    state = manager.pod_state
    return {
        "name": manager.backend.info.name,
        "gpu": manager.backend.info.gpu,
        "state": state.value,
        "label": POD_LABELS[state],
        "confirmed_at": _time(manager.obs.taken_at),
        "stop_blockers": manager.pod_stop_blockers(),
        "blocked_reason": manager.blocked_reason(),
    }


def _billing(manager: Manager) -> dict[str, Any] | None:
    """取得できない接続先では None。画面は「未取得」と出し、金額を作らない。"""
    billing = manager.billing()
    if billing is None:
        return None
    return {
        "active": billing.active,
        "seconds": round(billing.seconds, 3),
        "rate": str(billing.rate),
        # 丸めるのはここだけ。稼働秒数と単価は丸めずに保持している
        "display": format_usd(billing.amount),
    }


def _metrics(manager: Manager) -> dict[str, Any]:
    obs = manager.obs
    gpu, host = obs.gpu, obs.host
    return {
        # known=False のときの値は「最後に確認できた値」で、現在値ではない
        "known": manager.known,
        "stopped": obs.pod.phase is PodPhase.STOPPED,
        "taken_at": _time(obs.taken_at),
        "gpu": None
        if gpu is None
        else {
            "utilization_percent": gpu.utilization_percent,
            "vram_used_mib": gpu.vram_used_mib,
            "vram_total_mib": gpu.vram_total_mib,
            "temperature_c": gpu.temperature_c,
            "power_w": gpu.power_w,
            "power_limit_w": gpu.power_limit_w,
        },
        "host": None
        if host is None
        else {"ram_used_gb": host.ram_used_gb, "ram_total_gb": host.ram_total_gb},
    }


def _service(manager: Manager, spec: AiSpec) -> dict[str, Any]:
    state = manager.ai_state(spec.id)
    labels = LIVE_AI_LABELS if manager.backend.info.live else AI_LABELS
    current = manager.occupant()
    jobs = manager.active_jobs(spec.id)
    if manager.ai_failure is not None:
        mode = "recover"
    elif current is None or current == spec.id:
        mode = "start"
    else:
        mode = "wait" if manager.active_jobs(current) else "switch"
    return {
        "id": spec.id,
        "name": spec.name,
        "summary": spec.summary,
        "model": spec.model,
        "model_id": spec.model_id,
        "runtime": spec.runtime,
        "open_label": spec.open_label,
        "storage_gb": spec.storage_gb,
        "state": state.value,
        "label": labels[state],
        "note": _service_note(manager, spec.id, state),
        "active_jobs": len(jobs),
        # 起動ボタンを押したときの流れ。start / switch（要確認）/ wait（処理中）/ recover
        "start_mode": mode,
        "start_reason": manager.start_reason(spec.id),
        "end_reason": manager.end_reason(spec.id),
        "job_reason": manager.job_reason(spec.id),
    }


def _service_note(manager: Manager, service_id: str, state: AiState) -> str | None:
    op = manager.op
    if op is not None and op.target == service_id and state is AiState.STOPPED:
        return "VRAMの解放を確認してから起動します。"
    reservation = manager.reservation
    if reservation is not None and reservation.target == service_id:
        return f"「{ai_name(reservation.source)}」の処理が終わったら起動します。"
    return None


def _operation(manager: Manager, op: Operation | None) -> dict[str, Any] | None:
    if op is None:
        return None
    if op.kind is OpKind.POD_STOP:
        title = "アイドル停止を実行しています" if op.reason == "idle" else "Podを停止しています"
    elif op.target is not None and op.source is not None and op.source != op.target:
        title = f"「{ai_name(op.target)}」へ切り替えています"
    elif op.target is not None:
        title = f"「{ai_name(op.target)}」を起動しています"
    else:
        title = f"「{ai_name(op.source or '')}」を終了しています"
    return {
        "id": op.id,
        "kind": op.kind.value,
        "title": title,
        "source": op.source,
        "target": op.target,
        "stages": _stages(op),
        "number": min(op.index + 1, len(op.stages)),
        # 監視が切れている間は、確認できないため手順を進めない
        "paused": not manager.known,
    }


def _stages(op: Operation) -> list[dict[str, str]]:
    return [{"label": stage.label, "status": stage.status.value} for stage in op.stages]


def _failure(manager: Manager, failure: Failure) -> dict[str, Any]:
    stages = manager.last_op if failure.stage_label is not None else None
    return {
        "scope": failure.scope,
        "code": failure.code,
        "title": failure.title,
        "at": _time(failure.at),
        "cause": failure.cause,
        "effect": failure.effect,
        "remedies": list(failure.remedies),
        "actions": [
            {"id": a.id, "label": a.label, "primary": a.primary} for a in failure.actions
        ],
        "raw": failure.raw,
        "raw_masked": failure.raw_masked,
        "service": failure.service,
        "target": failure.target,
        "stage": None
        if failure.stage_label is None
        else {
            "label": failure.stage_label,
            "number": failure.stage_number,
            "total": failure.stage_total,
        },
        "stages": _stages(stages) if stages is not None else [],
    }


def _jobs(obs: Observation) -> list[dict[str, Any]]:
    """実行中・待ちをすべてと、終わったものを新しい順に少しだけ。

    結果や会話が画面に残っているものは、使った設定を確かめられるように古くても含める。
    """
    shown = {f.job for f in obs.files} | {m["job"] for m in obs.workspace.get("messages", [])}
    active = [j for j in obs.jobs if j.status in (JobStatus.RUNNING, JobStatus.QUEUED)]
    ended = [j for j in reversed(obs.jobs) if j not in active]
    finished = [j for n, j in enumerate(ended) if n < RECENT_JOBS or j.id in shown]
    return [
        {
            "id": job.id,
            "service": job.service,
            "title": job.title,
            "status": job.status.value,
            "progress": job.progress,
            "created_at": _time(job.created_at),
            "finished_at": _time(job.finished_at),
            "code": job.code,
            "settings": [
                {"key": s.key, "label": s.label, "text": s.text, "changed": s.changed}
                for s in job.settings
            ],
            "note": job.note,
            "stopping": job.stopping,
            # 失敗した原因と次の操作。会話の画面に、そのまま出す
            "failure": list(job_failure(job.code)) if job.status is JobStatus.FAILED else None,
        }
        for job in active + finished
    ]


def _file(f: FileReading) -> dict[str, Any]:
    return {
        "id": f.id,
        "area": f.area.value,
        "kind": f.kind,
        "name": f.name,
        "path": f.path,
        "size_bytes": f.size_bytes,
        "created_at": _time(f.created_at),
        "evacuation": f.evacuation.value,
        # 停止の確認で、どの内容を確かめたのかを送り返すために使う
        "version": f.version,
        "service": f.service,
        "title": f.title,
        "media": f.media,
        "preview": f.preview,
        "job": f.job,
    }


def _storage(manager: Manager) -> dict[str, Any]:
    s = manager.obs.storage
    temp_free = None
    if s.temp_total_gb is not None and s.temp_used_gb is not None and manager.known:
        temp_free = round(s.temp_total_gb - s.temp_used_gb, 1)
    quota_left = None
    if s.account_free_quota_gb is not None and s.account_used_gb is not None and manager.known:
        quota_left = round(max(0.0, s.account_free_quota_gb - s.account_used_gb), 1)
    return {
        "temp_total_gb": s.temp_total_gb,
        "temp_free_gb": temp_free,
        "volume_name": s.volume_name,
        "volume_mount": s.volume_mount,
        "volume_used_gb": s.volume_used_gb,
        "free_quota_gb": s.account_free_quota_gb,
        "account_used_gb": s.account_used_gb,
        "free_quota_left_gb": quota_left,
    }


def _idle(manager: Manager) -> dict[str, Any] | None:
    """Podを止められない接続先では、自動停止そのものがないので None。"""
    if not manager.backend.abilities.pod:
        return None
    status = manager.idle_status()
    return {
        "phase": status.phase.value,
        "idle_seconds": round(status.idle_seconds),
        "seconds_to_notice": _whole(status.seconds_to_notice),
        "seconds_to_stop": _whole(status.seconds_to_stop),
        "overdue": status.overdue,
        "extended": status.extended,
        "holds": [{"code": h.code, "label": h.label} for h in status.holds],
        # 有効にする前でも、いま保留になる条件を確認できるように渡す
        "current_holds": [
            {"code": h.code, "label": h.label}
            for h in (manager.idle_holds() if manager.pod_state is not PodState.STOPPED else ())
        ],
    }


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def _settings(manager: Manager) -> dict[str, Any] | None:
    if not manager.backend.abilities.pod:
        return None
    idle = manager.settings.idle
    return {
        "rate": str(manager.settings.rate),
        "idle_enabled": idle.enabled,
        "idle_minutes": idle.idle_minutes,
        "notice_minutes": idle.notice_minutes,
        "extend_minutes": idle.extend_minutes,
    }


def log_entry(entry: LogEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "at": _time(entry.at),
        "target": entry.target,
        "operation": entry.operation,
        "result": entry.result.value,
        "result_label": RESULT_LABELS[entry.result],
        "message": entry.message,
        "remedy": entry.remedy,
        "code": entry.code,
        "raw": entry.raw,
        "masked": entry.masked,
    }
