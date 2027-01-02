"""版の組み立て。

配布物を一時領域へ取り込んで照合し、版のフォルダーに展開して、外部と通信せずに導入する。
日本語で使えることまで確かめてから installed.json を置く。これがない版は、途中のものとして使わない。
"""

import gzip
import hashlib
import os
import re
import subprocess
import tarfile
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import japanese, problems, processes
from .area import INSTALLED, Area, Version, list_files, remove, write_json
from .kit import Digest, Manifest, Part, Release, read_part
from .report import Report
from .runtime import Runtime, base_environment

# 導入が終わらないときに、あきらめるまでの時間
_INSTALL_SECONDS = 900
_DISK_FULL = re.compile(r"\[Errno (?:28|122)\]|\[WinError (?:112|39)\]|No space left on device")


class Builder:
    def __init__(self, area: Area, release: Release, manifest: Manifest, target: str, report: Report) -> None:
        self._area = area
        self._release = release
        self._manifest = manifest
        self._target = target
        self._report = report
        self._folder = area.versions_folder / release.name
        self._parts = {part.id: part for part in manifest.parts_for(target)}

    def build(self) -> Version:
        runtime = Runtime(self._folder)
        try:
            with self._step(problems.COPY):
                self._clear()
                for part in self._parts.values():
                    self._copy(part)
            with self._step(problems.UNPACK):
                self._folder.mkdir()
                self._unpack_python(runtime)
                self._unzip(self._parts["manager"], runtime.manager)
                self._unzip(self._parts["japanese"], runtime.japanese)
                (self._area.work / self._parts["restorer"].file).replace(runtime.restorer)
            with self._step(problems.INSTALL):
                self._install(runtime)
            with self._step(problems.JAPANESE):
                japanese.configure(runtime)
                findings = japanese.examine(self._area, runtime)
            for finding in findings:
                self._report.found(finding.label, finding.result, finding.detail)
            with self._step(problems.SEAL):
                return self._seal()
        except Exception:
            # 途中のものを片付ける。消せずに残っても、完成の印がないので使われない
            try:
                self._clear()
            except OSError:
                pass
            raise

    @contextmanager
    def _step(self, stage: str) -> Iterator[None]:
        """1つの工程。書き込みの失敗を、利用者に分かる説明に変える。"""
        with self._report.step(stage):
            try:
                yield
            except OSError as error:
                raise self._area.write_problem(stage, error) from None

    def _clear(self) -> None:
        """この版の途中のものと、作業用のファイルを消す。"""
        # 前の回が強制終了されていると、導入の処理だけが動き続けていることがある
        for pid in processes.running_in(self._folder):
            if start := processes.started(pid):
                processes.terminate(pid, start)
        for path in (self._folder, *self._area.work.iterdir()):
            remove(path)

    def _copy(self, part: Part) -> None:
        """復元元からは1度だけ読み、書きながら照合する。"""
        digest = Digest(self._release, part)
        with (self._area.work / part.file).open("wb") as writer:
            for chunk in read_part(self._release, part):
                digest.add(chunk)
                writer.write(chunk)
        digest.check()

    def _unpack_failed(self, part: Part, detail: str) -> problems.Problem:
        return problems.unpack_failed(self._release.name, part.file, detail)

    def _unpack_python(self, runtime: Runtime) -> None:
        part = self._parts["python"]
        try:
            with tarfile.open(self._area.work / part.file, "r:gz") as archive:
                # 展開先の外へ出るファイルやリンクがあれば、展開せずに止まる
                archive.extractall(self._folder, filter="data")
        except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError) as error:
            raise self._unpack_failed(part, problems.original(error)) from None
        if not runtime.python.is_file():
            raise self._unpack_failed(part, "Pythonの実行ファイルが入っていません")

    def _unzip(self, part: Part, folder: Path) -> None:
        """一覧表にあるファイルだけを取り出し、1つずつ照合する。"""
        try:
            with zipfile.ZipFile(self._area.work / part.file) as archive:
                for file in part.files:
                    data = archive.read(file.path)
                    if (len(data), hashlib.sha256(data).hexdigest()) != (file.size, file.sha256):
                        raise self._unpack_failed(part, f"{file.path} が、一覧表と一致しません")
                    path = folder / file.path
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
        except (zipfile.BadZipFile, zlib.error, KeyError, EOFError, NotImplementedError) as error:
            raise self._unpack_failed(part, problems.original(error)) from None

    def _install(self, runtime: Runtime) -> None:
        part = self._parts["packages"]
        packages, temporary = self._area.work / "packages", self._area.work / "tmp"
        self._unzip(part, packages)
        temporary.mkdir()
        # wheelのファイル名は「名前-版-…」で始まる。版とハッシュ値が一致するものだけを入れる
        rows = [(*file.path.split("-")[:2], file.sha256) for file in part.files]
        requirements = self._area.work / "requirements.txt"
        lines = [f"{name}=={version} --hash=sha256:{value}\n" for name, version, value in rows]
        requirements.write_text("".join(lines), encoding="utf-8")
        command = [
            runtime.python, "-I", "-X", "utf8", "-m", "pip", "install",
            # 外部へ取りに行かず、PCのpipの設定も読まない
            "--no-index", "--isolated", "--no-cache-dir", "--disable-pip-version-check",
            "--find-links", packages, "--require-hashes", "--no-deps", "--no-compile",
            "--no-input", "--no-warn-script-location", "--root-user-action", "ignore",
            "--progress-bar", "off", "--requirement", requirements,
        ]  # fmt: skip
        places = dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary))
        try:
            result = subprocess.run(
                [str(item) for item in command],
                cwd=self._area.work,
                env=base_environment() | places | {"PIP_CONFIG_FILE": os.devnull},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_INSTALL_SECONDS,
            )
        except subprocess.TimeoutExpired:
            raise problems.install_failed(f"{_INSTALL_SECONDS}秒たっても終わりません") from None
        if result.returncode:
            raw = result.stdout[-3000:].strip()
            if _DISK_FULL.search(result.stdout):
                raise problems.disk_full(problems.INSTALL, self._area.root, raw=raw)
            raise problems.install_failed(raw)

    def _seal(self) -> Version:
        """ここまでにできたファイルの一覧を残す。この記録があることが、完成した印になる。"""
        files = list_files(self._folder)
        record = {
            "release": self._release.name,
            "content": self._manifest.content,
            "target": self._target,
            "modes": list(self._manifest.modes),
            "restored_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "bytes": sum(size for size in files.values() if isinstance(size, int)),
            "files": files,
        }
        write_json(self._folder / INSTALLED, record)
        return Version(self._release.name, self._folder, record)
