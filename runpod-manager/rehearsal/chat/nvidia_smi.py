"""模擬試験用の nvidia-smi。推論サーバーの代わりが動いている間だけ、VRAMが増えたように見せる。"""

import json
import socket
import sys
from pathlib import Path

FOLDER = Path(__file__).resolve().parent


def server_is_running(port):
    try:
        socket.create_connection(("127.0.0.1", port), 0.25).close()
    except OSError:
        return False
    return True


def main():
    now = json.loads((FOLDER / "scenario.json").read_text(encoding="utf-8"))
    if not now["gpu_visible"]:
        print("NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.")
        return 9
    port = json.loads((FOLDER / "rehearsal.json").read_text(encoding="utf-8"))["port"]
    used = now["vram_before"]
    if server_is_running(port):
        used += json.loads((FOLDER / "vram.json").read_text(encoding="utf-8"))["mib"]
    elif now["vram_leak"]:
        used += now["vram_leak"]
    total = now["vram_total"]
    rows = {
        "name": "NVIDIA A40（模擬）",
        "memory.total": total, "memory.used": used, "memory.free": total - used,
        "utilization.gpu": 0, "temperature.gpu": 41, "power.draw": "75.20", "power.limit": "[N/A]",
    }  # fmt: skip
    fields = sys.argv[1].removeprefix("--query-gpu=").split(",")
    sys.stdout.buffer.write((", ".join(str(rows[field]) for field in fields) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
