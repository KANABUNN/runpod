"""会話の模擬試験の用意。

本物のモデル、推論サーバー、GPUの代わりを、専用のフォルダーに作る。外部には接続しない。
管理画面は、本番と同じ手順（記録の照合、展開、起動、応答の確認）で、これを動かす。

    <フォルダー>/
      rehearsal.json   管理画面に渡す構成（ポート、代わりのファイルの表、待ち時間）
      scenario.json    代わりの推論サーバーの振る舞い。動いている間も書き換えられる
      requests.jsonl   推論サーバーに届いた内容の控え
      nvidia-smi.py    GPUの代わり
      models/          代わりのモデルと、推論サーバーの配布物。本番と同じ並び
"""

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

from model_lock import RECORD, parse

HERE = Path(__file__).resolve().parent
# 本物（8080番）とは別の番号を使い、取り違えを防ぐ
PORT = 18080

# 代わりの推論サーバーの、ふつうの振る舞い
DEFAULTS: dict[str, Any] = {
    # 起動
    "load_seconds": 0.2,
    "exit_code": None,
    "exit_line": "",
    "key": "check",
    "alias": None,
    "build_info": "b0-rehearsal",
    "vision": True,
    "n_ctx": None,
    "gpu": True,
    "ignore_stop": False,
    # GPU
    "gpu_visible": True,
    "vram_total": 46068,
    "vram_before": 412,
    "vram_model": 35200,
    "vram_leak": 0,
    # 返答
    "reply": "normal",
    "text": None,
    "first_seconds": 0.0,
    "piece_seconds": 0.002,
    "break_after": 5,
    "split": 0,
    "keep_busy": 0,
    "slot_stuck": False,
    "silent_after_ready": False,
    "count": "normal",
    "count_seconds": 0.0,
    "extra_tokens": 0,
}

# 試験では短く待つ。段階の順番と、確かめる内容は本番と同じ
WAITS = {
    "prepare": 30, "launch": 20, "respond": 15, "shutdown": 15, "vram_release": 10, "interrupt": 5,
    "grace": 5, "first": 5, "silence": 3, "answer": 3, "count": 10, "lost": 3, "poll": 0.05, "watch": 0.5,
}  # fmt: skip


def _archive(files: dict[str, bytes | str]) -> bytes:
    """本物と同じく、先頭に1つのフォルダーがある配布物。値が文字列なら、別名（リンク）。"""
    packed = io.BytesIO()
    with (
        gzip.GzipFile(fileobj=packed, mode="wb", mtime=0) as stream,
        tarfile.open(fileobj=stream, mode="w") as tar,
    ):
        for name, content in files.items():
            info = tarfile.TarInfo(f"rehearsal/{name}")
            if isinstance(content, str):
                info.type, info.linkname = tarfile.SYMTYPE, content
                tar.addfile(info)
            else:
                info.size, info.mode = len(content), 0o755
                tar.addfile(info, io.BytesIO(content))
    return packed.getvalue()


def _bundle(repo_id: str, files: dict[str, bytes]) -> dict[str, Any]:
    return {
        "repo_id": repo_id,
        "revision": "rehearsal",
        "files": [
            {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in files.items()
        ],
    }


def build(
    folder: Path,
    *,
    port: int = PORT,
    models: Path | None = None,
    waits: dict[str, float] | None = None,
    **changes: Any,
) -> Path:
    """用意を作り、その場所を返す。`models` を渡すと、代わりのモデルをその場所に置く。"""
    folder.mkdir(parents=True, exist_ok=True)
    server = (HERE / "server.py").read_text(encoding="utf-8")
    server = server.replace('"@FOLDER@"', json.dumps(str(folder.resolve()), ensure_ascii=False))
    model_files = {
        "rehearsal-model.gguf": "模擬試験用。本物のモデルではありません\n".encode() * 40,
        "rehearsal-mmproj.gguf": "模擬試験用。本物の画像入力部ではありません\n".encode() * 20,
    }
    server_files = {
        "rehearsal-server.tar.gz": _archive(
            {
                "llama-server": server.encode("utf-8"),
                "libllama.so.0": b"rehearsal",
                "libllama.so": "libllama.so.0",
            }
        ),
        "rehearsal-cudart.tar.gz": _archive({"libcudart.so.12": b"rehearsal"}),
    }
    table = {
        "model": _bundle("rehearsal/gemma-rehearsal", model_files),
        "server": _bundle("rehearsal/llama-rehearsal", server_files)
        | {"version": "rehearsal", "build": "b0", "glibc": "2.28"},
    }
    lock = parse(json.dumps(table).encode("utf-8"))
    place = models or folder / "models"
    for bundle, files in ((lock.model, model_files), (lock.server, server_files)):
        target = bundle.folder(place)
        target.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (target / name).write_bytes(data)
        (target / RECORD).write_text(json.dumps(bundle.record()), encoding="utf-8")
    (folder / "nvidia-smi.py").write_bytes((HERE / "nvidia_smi.py").read_bytes())
    (folder / "vram.json").write_text('{"mib": 0}', encoding="utf-8")
    (folder / "requests.jsonl").write_bytes(b"")
    config = {
        "port": port,
        "lock": table,
        # 本物のモデルの大きさに合わせた目安
        "body_mib": 31124,
        "files_mib": 32269,
        "waits": WAITS | (waits or {}),
    }
    (folder / "rehearsal.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    behave(folder, **changes)
    return folder


def behave(folder: Path, **changes: Any) -> None:
    """代わりの推論サーバーの振る舞いを決める。書かなかった項目は、ふつうの振る舞いに戻る。"""
    unknown = set(changes) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"知らない項目です：{'、'.join(sorted(unknown))}")
    place = folder / "scenario.json"
    draft = place.with_suffix(".new")
    draft.write_text(json.dumps(DEFAULTS | changes, ensure_ascii=False), encoding="utf-8")
    for _ in range(100):
        try:
            draft.replace(place)
            return
        except PermissionError:  # 代わりの推論サーバーが読んでいる途中（Windows）
            continue
    raise PermissionError(place)


def received(folder: Path, kind: str | None = None) -> list[dict[str, Any]]:
    """推論サーバーに届いた内容。`kind` は start、count、chat、closed、stopped。"""
    rows = [
        json.loads(line)
        for line in (folder / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return [row for row in rows if kind in (None, row["kind"])]
