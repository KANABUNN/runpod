#!/usr/bin/env python3
"""模擬試験用の推論サーバー。

本物のモデルは使わず、届いた内容から決まった形の返答を作る。応答の形は llama.cpp v1.2.0 の
llama-server に合わせてある。復元用の一式には入れない。「どう振る舞うか」は scenario.json で変える。
"""

import argparse
import base64
import hashlib
import json
import os
import select
import signal
import socket
import struct
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FOLDER = Path("@FOLDER@")
# 置き去りになっても、いつまでも残らないようにする（秒）
LIFETIME = 900
TOKENS_PER_IMAGE = 280

COLORS = {
    "赤": (220, 40, 40), "青": (40, 80, 220), "緑": (40, 160, 70), "黄": (240, 210, 50),
    "白": (245, 245, 245), "黒": (15, 15, 15), "灰色": (128, 128, 128),
}  # fmt: skip


def scenario():
    return json.loads((FOLDER / "scenario.json").read_text(encoding="utf-8"))


_recording = threading.Lock()


def record(kind, **row):
    with _recording, (FOLDER / "requests.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps({"kind": kind, **row}, ensure_ascii=False) + "\n")


def use_vram(mib):
    place = FOLDER / "vram.json"
    draft = place.with_suffix(".new")
    draft.write_text(json.dumps({"mib": mib}), encoding="utf-8")
    for _ in range(50):
        try:
            draft.replace(place)
            return
        except PermissionError:  # 読んでいる途中（Windows）
            time.sleep(0.01)


# --- 画像を復号する --------------------------------------------------------


def decode(url):
    """データURIだけを受け付ける。本物と違い、外へ取りには行かない。"""
    head, _, body = url.partition(",")
    if head not in ("data:image/png;base64", "data:image/jpeg;base64"):
        raise ValueError("not a data URI")
    data = base64.b64decode(body, validate=True)
    found = {"mime": head[5:-7], "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if found["mime"] == "image/png":
        width, height, pixels = png_pixels(data)
        middle = ((height // 2) * width + width // 2) * 3
        color = tuple(pixels[middle : middle + 3])
        found |= {"pixels": hashlib.sha256(pixels).hexdigest(), "center": list(color)}
    else:
        width, height = jpeg_size(data)
    return found | {"width": width, "height": height}


def png_pixels(data):
    """8ビットのRGBかRGBAだけを扱う。試験で使う画像には足りる。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    at, packed = 8, b""
    width = height = depth = kind = 0
    while at < len(data):
        (length, name) = struct.unpack_from(">I4s", data, at)
        body = data[at + 8 : at + 8 + length]
        at += 12 + length
        if name == b"IHDR":
            width, height, depth, kind = struct.unpack_from(">IIBB", body)
        elif name == b"IDAT":
            packed += body
    if depth != 8 or kind not in (2, 6):
        raise ValueError("unsupported PNG")
    size = 3 if kind == 2 else 4
    raw, row = zlib.decompress(packed), width * size
    before, lines = bytearray(row), []
    for y in range(height):
        start = y * (row + 1)
        line = bytearray(raw[start + 1 : start + 1 + row])
        unfilter(raw[start], line, before, size)
        before = line
        lines.append(bytes(line) if size == 3 else b"".join(line[x : x + 3] for x in range(0, row, 4)))
    return width, height, b"".join(lines)


def unfilter(way, line, before, size):
    for x in range(len(line)) if way else ():
        left = line[x - size] if x >= size else 0
        above = before[x]
        corner = before[x - size] if x >= size else 0
        if way == 4:
            guess = left + above - corner
            far = [abs(guess - value) for value in (left, above, corner)]
            add = (left, above, corner)[far.index(min(far))]
        else:
            add = {1: left, 2: above, 3: (left + above) // 2}[way]
        line[x] = (line[x] + add) & 255


def jpeg_size(data):
    at = 2
    while at < len(data):
        marker = data[at + 1]
        (length,) = struct.unpack_from(">H", data, at + 2)
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack_from(">HH", data, at + 5)
            return width, height
        at += 2 + length
    raise ValueError("not a JPEG")


# --- 返答を作る ------------------------------------------------------------


def read(messages):
    """届いた会話を、文章と画像に分ける。"""
    rows = []
    for message in messages:
        content = message["content"]
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
        images = [decode(part["image_url"]["url"]) for part in parts if part["type"] == "image_url"]
        text = "".join(part["text"] for part in parts if part["type"] == "text")
        order = [part["type"] for part in parts]
        rows.append({"role": message["role"], "text": text, "images": images, "order": order})
    return rows


def count(rows):
    """文字数から、決まった規則で作る。本物の数え方とは違う。"""
    return sum(len(row["text"]) + 4 + TOKENS_PER_IMAGE * len(row["images"]) for row in rows) + 2


def color_name(color):
    return min(COLORS, key=lambda name: sum((a - b) ** 2 for a, b in zip(COLORS[name], color, strict=True)))


def describe(number, image):
    text = f"{number}枚目は {image['width']}×{image['height']} 画素"
    if "center" in image:
        text += f"で、中央は{color_name(image['center'])}"
    return text + "です。"


def answer(rows):
    asked = [row for row in rows if row["role"] == "user"]
    last = asked[-1]
    earlier = [image for row in asked[:-1] for image in row["images"]]
    lines = [f"【模擬試験の返答】{len(asked)}回目の質問を受け取りました。"]
    if last["images"]:
        lines += [describe(number, image) for number, image in enumerate(last["images"], 1)]
    elif earlier:
        lines.append(f"前に受け取った{len(earlier)}枚の画像も見ています。" + describe(1, earlier[0]))
    if rows[0]["role"] == "system":
        lines.append(f"基本指示は「{rows[0]['text'][:30]}」です。")
    if last["text"]:
        lines.append(f"メッセージは「{last['text'][:60]}」でした。")
    return "\n".join(lines) + "\n日本語の途中で分けて送っています。🍎"


# --- 応答する --------------------------------------------------------------


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address):
        pass  # 切断は試験の一部


class State:
    def __init__(self, options):
        self.options = options
        self.keys = Path(options.api_key_file).read_text(encoding="ascii").split()
        self.loaded = False
        self.slot = threading.Lock()
        self.busy = False
        self.tasks = 0


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: State

    def log_message(self, *_):
        pass

    def send(self, status, value):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def refuse(self, status, kind, message):
        self.send(status, {"error": {"code": status, "message": message, "type": kind}})

    def allowed(self, now):
        if self.path == "/health":
            return True
        if now["key"] == "ignore":
            return True
        given = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if given in self.state.keys and now["key"] == "check":
            return True
        self.refuse(401, "authentication_error", "Invalid API Key")
        return False

    def do_GET(self):
        now = scenario()
        if not self.allowed(now):
            return
        if not self.state.loaded:
            self.refuse(503, "unavailable_error", "Loading model")
            return
        match self.path:
            case "/health":
                if now["silent_after_ready"]:
                    time.sleep(60)
                self.send(200, {"status": "ok"})
            case "/v1/models":
                self.send(200, {"object": "list", "data": [self.model(now)]})
            case "/props":
                self.send(200, self.props(now))
            case "/slots":
                self.send(200, [self.slot_row(now)])
            case _:
                self.refuse(404, "not_found_error", "File Not Found")

    def model(self, now):
        modalities = ["text", "image"] if now["vision"] else ["text"]
        return {
            "id": now["alias"] or self.state.options.alias,
            "object": "model",
            "architecture": {"input_modalities": modalities, "output_modalities": ["text"]},
            "owned_by": "llamacpp",
            "meta": {"n_ctx": now["n_ctx"] or self.state.options.ctx_size, "n_ctx_train": 262144},
        }

    def props(self, now):
        return {
            "default_generation_settings": {"n_ctx": now["n_ctx"] or self.state.options.ctx_size},
            "total_slots": self.state.options.parallel,
            "model_alias": now["alias"] or self.state.options.alias,
            "modalities": {"vision": now["vision"], "audio": False, "video": False},
            "build_info": now["build_info"],
        }

    def slot_row(self, now):
        # 本物と同じく、利用者の文章は入れない
        return {
            "id": 0,
            "n_ctx": self.state.options.ctx_size,
            "is_processing": self.state.busy or now["slot_stuck"],
            "id_task": self.state.tasks,
        }

    def do_POST(self):
        now = scenario()
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if not self.allowed(now):
            return
        request = json.loads(body)
        try:
            rows = read(request["messages"])
        except (ValueError, KeyError, struct.error, zlib.error):
            # 本物の説明文には、入力の一部が入ることがある
            self.refuse(400, "invalid_request_error", f"Failed to load image: {str(request)[:200]}")
            return
        if self.path == "/v1/chat/completions/input_tokens":
            self.count(now, rows)
        elif self.path == "/v1/chat/completions":
            self.complete(now, request, rows)
        else:
            self.refuse(404, "not_found_error", "File Not Found")

    def count(self, now, rows):
        time.sleep(now["count_seconds"])
        record("count", messages=len(rows), tokens=count(rows))
        if now["count"] == "refuse":
            self.refuse(500, "server_error", "cannot count")
            return
        self.send(200, {"object": "response.input_tokens", "input_tokens": count(rows) + now["extra_tokens"]})

    # --- 返答を少しずつ送る ------------------------------------------------

    def complete(self, now, request, rows):
        settings = {key: value for key, value in request.items() if key != "messages"}
        headers = sorted(name.lower() for name in self.headers)
        record("chat", messages=rows, settings=settings, headers=headers)
        with self.state.slot:
            self.state.tasks += 1
            self.state.busy = True
            extra = 600 if any(row["images"] for row in rows) else 0
            if now["gpu"]:
                use_vram(now["vram_model"] + extra)
            try:
                self.generate(now, rows)
            finally:
                if now["keep_busy"]:
                    time.sleep(now["keep_busy"])
                self.state.busy = False

    def generate(self, now, rows):
        way = now["reply"]
        time.sleep(now["first_seconds"])
        if way == "refuse":
            self.refuse(500, "server_error", f"failed: {rows[-1]['text']}")
            return
        if way == "never":
            self.wait_for_close(60)
            return
        text = now["text"] or answer(rows)
        pieces = [text[at : at + 2] for at in range(0, len(text), 2)]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.event({"choices": [{"index": 0, "finish_reason": None, "delta": {"role": "assistant", "content": None}}]})
        if way == "reasoning":
            for piece in ("内部の", "推論です"):
                self.event({"choices": [{"index": 0, "finish_reason": None, "delta": {"reasoning_content": piece}}]})
        for number, piece in enumerate([] if way == "empty" else pieces):
            if self.closed():
                record("closed", after=number)
                return
            if number == now["break_after"] and not self.break_here(way, rows):
                return
            self.event({"choices": [{"index": 0, "finish_reason": None, "delta": {"content": piece}}]})
            time.sleep(now["piece_seconds"])
        made = len(pieces)
        if way != "no_finish":
            finish = "length" if way == "length" else "stop"
            self.event({"choices": [{"index": 0, "finish_reason": finish, "delta": {}}]})
        usage = {"prompt_tokens": count(rows), "completion_tokens": made, "total_tokens": count(rows) + made}
        speed = 1 / max(now["piece_seconds"], 0.001)
        self.event({"choices": [], "usage": usage, "timings": {"predicted_n": made, "predicted_per_second": speed}})
        if way != "no_done":
            self.write(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")

    def break_here(self, way, rows):
        """途中で起きる失敗。続けてよければ True。"""
        match way:
            case "cut":
                self.connection.shutdown(socket.SHUT_RDWR)
            case "silent":
                self.wait_for_close(60)
            case "ping":
                # 合図だけが届き続け、文章は進まない
                try:
                    while not self.closed():
                        self.write(b":\n\n")
                        time.sleep(0.1)
                finally:
                    record("closed", after=None)
            case "error":
                message = f"failed while reading: {rows[-1]['text']}"
                self.event({"error": {"code": 500, "message": message, "type": "server_error"}})
                self.wfile.write(b"0\r\n\r\n")
            case "garbage":
                self.write(b"data: {broken\n\n")
                self.wait_for_close(5)
            case "die":
                print("ggml_cuda: CUDA error: out of memory", flush=True)
                os._exit(134)
            case _:
                return True
        return False

    def event(self, value):
        value |= {"model": self.state.options.alias, "object": "chat.completion.chunk"}
        self.write(b"data: " + json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n\n")

    def write(self, data):
        """scenario の split があれば、文字の途中でも分けて送る。"""
        size = scenario()["split"] or len(data)
        for at in range(0, len(data), size):
            part = data[at : at + size]
            self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.flush()

    def closed(self):
        readable, _, _ = select.select([self.connection], [], [], 0)
        try:
            return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def wait_for_close(self, seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until and not self.closed():
            time.sleep(0.02)
        record("closed", after=None)


# --- 起動 ------------------------------------------------------------------


def arguments():
    """本物と同じ引数だけを受け付ける。知らない引数では、本物と同じく起動しない。"""
    parser = argparse.ArgumentParser(allow_abbrev=False)
    add = parser.add_argument
    add("-m", dest="model", required=True)
    add("--mmproj", required=True)
    add("-ngl", dest="layers", required=True)
    add("-c", dest="ctx_size", type=int, required=True)
    add("-np", dest="parallel", type=int, required=True)
    add("--host", required=True)
    add("--port", type=int, required=True)
    add("--alias", required=True)
    add("--no-webui", action="store_true", required=True)
    add("--reasoning", choices=["on", "off", "auto"], required=True)
    add("--api-key-file", required=True)
    add("--offline", action="store_true")
    add("--cache-ram", type=int)
    add("--load-mode", choices=["auto", "none", "mmap", "mlock", "mmap+mlock", "dio"])
    return parser.parse_args()


def load(state, server):
    now = scenario()
    print("load_tensors: loading model tensors", flush=True)
    time.sleep(now["load_seconds"] / 2)
    if now["exit_code"] is not None:
        print(now["exit_line"], flush=True)
        os._exit(now["exit_code"])
    if now["gpu"]:
        use_vram(now["vram_model"] // 2)
    time.sleep(now["load_seconds"] / 2)
    if now["gpu"]:
        use_vram(now["vram_model"])
        print("load_tensors: offloaded 61/61 layers to GPU", flush=True)
    else:
        print("warning: no usable GPU found, --gpu-layers option will be ignored", flush=True)
    for path in (state.options.model, state.options.mmproj):
        Path(path).read_bytes()
    state.loaded = True
    print("main: server is listening", flush=True)
    time.sleep(LIFETIME)
    server.shutdown()


def main():
    options = arguments()
    record("start", arguments=sys.argv[1:], environment=sorted(os.environ), folder=os.getcwd(), pid=os.getpid())
    use_vram(0)
    Handler.state = state = State(options)
    try:
        server = Server((options.host, options.port), Handler)
    except OSError:
        print("error: couldn't bind HTTP server socket", flush=True)
        return 1

    def stop(*_):
        if scenario()["ignore_stop"]:
            return
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=load, args=(state, server), daemon=True).start()
    server.serve_forever(poll_interval=0.05)
    server.server_close()
    record("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
