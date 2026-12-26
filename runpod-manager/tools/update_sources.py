"""復元用の一式に入れるものの取得元（`prepare/sources.json`）を作り直す。

    python -m tools.update_sources

版を上げるときにだけ使う保守用の道具で、利用者が動かす必要はない。依存関係の解決に `uv` を使い、
配布元（PyPIとGitHub）が公開している大きさとハッシュ値を書き写す。準備（`python -m prepare`）は、
この表にあるものだけを取得し、ハッシュ値が合わなければ使わない。
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

OUTPUT = Path(__file__).resolve().parents[1] / "prepare" / "sources.json"

# 日本語パックは、同じ 4.5 系のJupyterLab用に作られている。片方だけを上げない
REQUIREMENTS = ("jupyterlab==4.5.11", "jupyterlab-language-pack-ja-JP==4.5.post3")
PYTHON_VERSION = "3.13.18"
PYTHON_BUILD = "20261215"
# 日常の漢字と記号（JIS X 0208）がすべてそろう版。同じ書体でも、2.005 には「唾」が、
# Noto Sans JP 2.004 には「≒」がない。版を変えるときは、復元後の「日本語フォント」の確認で分かる
FONT_VERSION = "2.004"
# 公開されたばかりの版は、不具合や不正な混入がまだ見つかっていないことがあるため避ける
SETTLED_DAYS = 10

TARGETS: dict[str, dict[str, Any]] = {
    "linux-x86_64": {
        "label": "Linux（x86_64、glibc 2.28以上）",
        "system": "Linux",
        "machine": "x86_64",
        "glibc": "2.28",
    },
    "windows-amd64": {"label": "Windows（64ビット）", "system": "Windows", "machine": "AMD64"},
}
UV_PLATFORMS = {
    "linux-x86_64": "x86_64-manylinux_2_28",
    "windows-amd64": "x86_64-pc-windows-msvc",
}
PYTHON_PLATFORMS = {
    "linux-x86_64": "x86_64-unknown-linux-gnu",
    "windows-amd64": "x86_64-pc-windows-msvc",
}
OLD_MANYLINUX = {"manylinux1": 5, "manylinux2010": 12, "manylinux2014": 17}

Json = dict[str, Any]


def read(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "runpod-manager-sources"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


# --- パッケージ --------------------------------------------------------


def resolve(target: str, until: date) -> dict[str, str]:
    """その環境で必要になるパッケージの名前と版。"""
    with tempfile.TemporaryDirectory() as folder:
        wanted = Path(folder) / "requirements.in"
        wanted.write_text("\n".join(REQUIREMENTS), encoding="utf-8")
        done = subprocess.run(
            [
                "uv", "pip", "compile", str(wanted), "--no-config", "--no-header", "--no-annotate",
                "--quiet", "--only-binary", ":all:", "--exclude-newer", until.isoformat(),
                "--python-version", PYTHON_VERSION, "--python-platform", UV_PLATFORMS[target],
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )  # fmt: skip
    if done.returncode:
        raise SystemExit(f"{target} の依存関係を解決できません：\n{done.stderr}")
    return dict(line.split("==") for line in done.stdout.split())


def fitness(file_name: str, target: str) -> int:
    """その環境で使えるwheelなら1以上。大きいほど、その環境に合わせて作られている。"""
    *_, pythons, abis, platforms = file_name.removesuffix(".whl").split("-")
    minor = int(PYTHON_VERSION.split(".")[1])
    scores = [0]
    for python in pythons.split("."):
        for abi in abis.split("."):
            if (python, abi) == (f"cp3{minor}", f"cp3{minor}"):
                fit = 3000
            elif abi == "abi3" and re.fullmatch(r"cp3\d+", python) and int(python[3:]) <= minor:
                fit = 2000 + int(python[3:])
            elif abi == "none" and python in ("py3", f"cp3{minor}"):
                fit = 1000
            else:
                continue
            for platform in platforms.split("."):
                if platform == "any":
                    scores.append(fit)
                elif target == "windows-amd64" and platform == "win_amd64":
                    scores.append(fit + 100)
                elif target == "linux-x86_64" and (glibc := glibc_minor(platform)) is not None:
                    if glibc <= int(TARGETS[target]["glibc"].split(".")[1]):
                        scores.append(fit + 100 + glibc)
    return max(scores)


def glibc_minor(platform: str) -> int | None:
    if found := re.fullmatch(r"manylinux_2_(\d+)_x86_64", platform):
        return int(found.group(1))
    name = platform.removesuffix("_x86_64")
    return OLD_MANYLINUX.get(name) if platform.endswith("_x86_64") else None


def license_of(info: Json) -> str:
    if info.get("license_expression"):
        return info["license_expression"]
    named = [c.rsplit(" :: ", 1)[1] for c in info["classifiers"] if c.startswith("License :: OSI")]
    if named:
        return "、".join(sorted(named))
    first = (info.get("license") or "").strip().splitlines()
    return first[0].strip()[:60] if first else "配布物の表示を参照"


def packages(until: date) -> list[Json]:
    versions = {target: resolve(target, until) for target in TARGETS}
    wanted = sorted({item for found in versions.values() for item in found.items()})
    with ThreadPoolExecutor(8) as pool:
        pages = list(
            pool.map(lambda item: json.loads(read("https://pypi.org/pypi/{}/{}/json".format(*item))), wanted)
        )
    rows: dict[str, Json] = {}
    for (name, version), page in zip(wanted, pages, strict=True):
        if known := page.get("vulnerabilities"):
            raise SystemExit(f"{name} {version} には既知の脆弱性があります：{[v['id'] for v in known]}")
        wheels = [f for f in page["urls"] if f["packagetype"] == "bdist_wheel" and not f["yanked"]]
        for target in TARGETS:
            if versions[target].get(name) != version:
                continue
            best = max(wheels, key=lambda f: fitness(f["filename"], target), default=None)
            if best is None or not fitness(best["filename"], target):
                raise SystemExit(f"{name} {version} に、{target} 用のwheelがありません。")
            row = rows.setdefault(
                best["filename"],
                {
                    "name": page["info"]["name"],
                    "version": version,
                    "license": license_of(page["info"]),
                    "targets": [],
                    "file": best["filename"],
                    "url": best["url"],
                    "size": best["size"],
                    "sha256": best["digests"]["sha256"],
                },
            )
            row["targets"].append(target)
    return list(rows.values())


# --- Pythonとフォント -----------------------------------------------------


def python_runtime() -> Json:
    base = "https://github.com/astral-sh/python-build-standalone"
    release = json.loads(
        read(f"https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/{PYTHON_BUILD}")
    )
    files = []
    for target, platform in PYTHON_PLATFORMS.items():
        name = f"cpython-{PYTHON_VERSION}+{PYTHON_BUILD}-{platform}-install_only_stripped.tar.gz"
        [asset] = [a for a in release["assets"] if a["name"] == name]
        files.append(
            {
                "targets": [target],
                "file": name.replace("+", "-"),
                "url": f"{base}/releases/download/{PYTHON_BUILD}/{name.replace('+', '%2B')}",
                "size": asset["size"],
                "sha256": asset["digest"].removeprefix("sha256:"),
            }
        )
    return {
        "name": "Python",
        "version": PYTHON_VERSION,
        "license": "PSF-2.0（組み込まれた部品の条件は、展開した中のライセンス文を参照）",
        "home": base,
        "files": files,
    }


def font() -> Json:
    home = "https://github.com/adobe-fonts/source-han-sans"
    base = f"https://raw.githubusercontent.com/adobe-fonts/source-han-sans/{FONT_VERSION}R"
    files = []
    for name, path in (
        ("SourceHanSansJP-Regular.otf", "SubsetOTF/JP/SourceHanSansJP-Regular.otf"),
        ("SourceHanSansJP-Bold.otf", "SubsetOTF/JP/SourceHanSansJP-Bold.otf"),
        ("SourceHanSansJP-LICENSE.txt", "LICENSE.txt"),
    ):
        data = read(f"{base}/{path}")
        files.append(
            {
                "file": name,
                "url": f"{base}/{path}",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return {
        "name": "Source Han Sans JP（源ノ角ゴシック）",
        "version": FONT_VERSION,
        "license": "OFL-1.1",
        "home": home,
        "files": files,
    }


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m tools.update_sources")
    parser.add_argument(
        "--until",
        type=date.fromisoformat,
        default=date.today() - timedelta(days=SETTLED_DAYS),
        help=f"この日より前に公開された版だけを使う（初期値は{SETTLED_DAYS}日前）",
    )
    until = parser.parse_args().until
    table = {
        "format": 1,
        "settled": until.isoformat(),
        "targets": TARGETS,
        "python": python_runtime(),
        "font": font(),
        "packages": packages(until),
    }
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(json.dumps(table, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    for target in TARGETS:
        rows = [p for p in table["packages"] if target in p["targets"]]
        print(f"{target}：パッケージ {len(rows)}件、{sum(p['size'] for p in rows) / 1e6:.1f} MB")
    print(f"書き出しました：{OUTPUT.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
