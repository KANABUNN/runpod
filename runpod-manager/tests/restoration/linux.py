"""隔離したLinux環境の使い方。WSL（またはLinuxのPC自身）と、Docker。

どちらも、このPCにあるものだけを使い、取得や設定の変更はしない。
"""

import functools
import os
import subprocess

from tests.run_all import PROJECT, child_command

# Pythonが入っていない、glibc 2.28以上のイメージなら何でもよい。初期値は、開発に使ったPCにあったもの
IMAGE = os.environ.get("RESTORATION_IMAGE", "mariadb:10.5.22")
# 専用の名前空間。ネットワークは自分自身への接続だけになり、マウントと処理は外から見えず、終わると消える
_ISOLATED = ("unshare", "-Urnm", "--pid", "--fork", "--mount-proc")


def on_linux(*command: str) -> list[str]:
    """Linuxの側で、プロジェクトのフォルダーを開いて実行する。"""
    return ["wsl.exe", "--cd", str(PROJECT), "--exec", *command] if os.name == "nt" else [*command]


def isolated(name: str) -> list[str]:
    """試験のまとまりを、専用の名前空間の中で実行する。プロジェクトの中には何も書かない。"""
    return on_linux(*_ISOLATED, "python3", "-B", *child_command(name))


def _answer(command: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    # wsl.exe 自身の案内は、UTF-16で出てくる
    text = (done.stdout + done.stderr).replace(b"\0", b"").decode("utf-8", errors="replace")
    return done.returncode, text.strip()


@functools.cache
def problem() -> str | None:
    """Linuxでの試験を実施できない理由。"""
    script = "import os, platform, sys; sys.exit(sys.version_info < (3, 12) or platform.machine() != 'x86_64')"
    code, text = _answer(on_linux(*_ISOLATED, "python3", "-c", script))
    return f"WSLか、Python 3.12以上と unshare の使えるLinux（x86_64）がない（{text[-200:] or code}）" if code else None


@functools.cache
def docker_problem() -> str | None:
    """Dockerでの試験を実施できない理由。"""
    code, text = _answer(["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", IMAGE])
    if code or text != "linux/amd64":
        return f"Dockerが動いていないか、イメージ {IMAGE} がない（{text[-200:]}）"
    return None


def describe() -> str:
    """報告に載せる、WSLの環境。"""
    script = (
        "import platform; found = platform.freedesktop_os_release();"
        "print(found['PRETTY_NAME'], platform.release(), 'Python ' + platform.python_version(), ' '.join(platform.libc_ver()), sep='、')"
    )
    return _answer(on_linux("python3", "-c", script))[1]


def describe_docker() -> str:
    script = """. /etc/os-release; echo "$PRETTY_NAME"; echo "glibc $(ldd --version | sed -n '1s/.* //p')" """
    command = ["docker", "run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "sh", IMAGE, "-c", script]
    return f"{IMAGE}（{'、'.join(_answer(command)[1].splitlines())}）"
