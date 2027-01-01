"""復元を始める前の点検。永続領域にも一時領域にも書き込まない。

上から順に確かめ、続けられないことが分かった時点で、理由と次の操作を伝えて止まる。
"""

import os
from dataclasses import dataclass
from pathlib import Path

from . import problems
from .area import Area, Version
from .kit import DEMO, MODE_LABELS, PARTS, Digest, Kit, Manifest, Release, read_part
from .machine import Machine
from .report import NOTE, OK, SIMULATED, UNKNOWN, Report


@dataclass(frozen=True)
class Plan:
    """点検で決まった、これから使う版。"""

    release: Release
    manifest: Manifest
    target: str
    # すでに復元してあり、そのまま使える版。作る必要があれば None
    ready: Version | None


class Preflight:
    def __init__(self, kit: Kit, area: Area, machine: Machine, report: Report, *, rehearsal: bool) -> None:
        self._kit = kit
        self._area = area
        self._machine = machine
        self._report = report
        self._rehearsal = rehearsal

    def source(self, volume_id: str) -> None:
        """復元元が、指定された保存先そのものか。"""
        self._kit.look()
        if self._rehearsal:
            self._report.found("復元元の接続", SIMULATED, "普通のフォルダーを、マウントしたボリュームの代わりに使う")
        elif kind := self._machine.mounted(self._kit.root):
            self._report.found("復元元の接続", OK, f"{self._kit.root} にマウントされている（{kind}）")
        else:
            raise problems.source_not_mounted(self._kit.root)
        self._kit.check_identity(volume_id)
        self._report.found("識別番号", OK, f"指定した番号と一致（{volume_id}）")

    def run(
        self, volume_id: str, release_name: str | None, *, mode: str = DEMO, deep: bool = False
    ) -> Plan:
        """`deep` なら、すでに復元してあっても、配布物の中身まで読んで照合する。"""
        self.source(volume_id)
        self._separate()
        release, manifest = self._release(release_name)
        if mode not in manifest.modes:
            raise problems.mode_not_available(release.name, MODE_LABELS[mode])
        self._report.found("管理画面の種類", OK, f"{MODE_LABELS[mode]}（--mode {mode}）。AIは起動しない")
        target = self._environment(manifest)
        in_use = self._area.inspect()
        ready = self._ready(manifest) if in_use else None
        self._parts(release, manifest, target, deep=deep, needed=ready is None)
        self._place(release, manifest, target)
        self._space(manifest, target, ready)
        self._rest()
        return Plan(release, manifest, target, ready)

    def _separate(self) -> None:
        """一時領域と復元元が、同じ場所や、互いの中になっていないか。"""
        area, source = (
            os.path.normcase(os.path.realpath(path)) for path in (self._area.root, self._kit.root)
        )
        try:
            common = os.path.commonpath([area, source])
        except ValueError:
            return  # 別のドライブ
        if common in (area, source):
            raise problems.area_overlaps(self._area.root, self._kit.root)

    def _release(self, name: str | None) -> tuple[Release, Manifest]:
        release, skipped = self._kit.choose(name)
        manifest = self._kit.manifest(release)
        self._report.found("使う版", OK, f"{release.name}（{manifest.created_at[:10]} に準備）")
        if skipped:
            self._report.found("途中の版", NOTE, f"準備が途中で止まっているため、使わない：{'、'.join(skipped)}")
        return release, manifest

    def _environment(self, manifest: Manifest) -> str:
        target = self._machine.target
        wanted = manifest.targets.get(target or "")
        if target is None or wanted is None:
            labels = [t.label for t in manifest.targets.values()]
            raise problems.wrong_target(manifest.release, self._machine.description, labels)
        if missing := set(PARTS) - {part.id for part in manifest.parts_for(target)}:
            detail = f"{'、'.join(sorted(missing))} の記載がありません"
            raise problems.list_broken(manifest.release, detail)
        if wanted.glibc:
            glibc = self._machine.glibc
            if glibc is None or glibc < wanted.glibc:
                found = ".".join(map(str, glibc)) if glibc else "なし"
                here = f"{self._machine.description}、glibc {found}"
                raise problems.wrong_target(manifest.release, here, [wanted.label])
        self._report.found("対象の環境", OK, wanted.label)
        version, place = self._machine.python
        self._report.found("復元に使うPython", OK, f"{version}（{place}）")
        return target

    def _ready(self, manifest: Manifest) -> Version | None:
        version = self._area.version(manifest.release)
        if version is None:
            return None
        if version.content != manifest.content:
            self._report.found("復元済みの版", NOTE, "同じ名前で中身の違う版があるため、作り直す")
            return None
        if damage := version.damage():
            detail = f"{len(damage)}件のファイルが、復元したときと違うため、作り直す（{damage[0]} など）"
            self._report.found("復元済みの版", NOTE, detail)
            return None
        self._report.found("復元済みの版", OK, "そのまま使える。取り込みと導入はしない")
        return version

    def _parts(self, release: Release, manifest: Manifest, target: str, *, deep: bool, needed: bool) -> None:
        if not needed and not deep:
            return
        parts = manifest.parts_for(target)
        self._kit.check_parts(release, parts)
        total = problems.size(sum(part.size for part in parts))
        if not deep:
            self._report.found("配布物", OK, f"{len(parts)}件、{total}。中身は取り込むときに照合する")
            return
        for part in parts:
            digest = Digest(release, part)
            for chunk in read_part(release, part):
                digest.add(chunk)
            digest.check()
        self._report.found("配布物", OK, f"{len(parts)}件、{total}。中身まで一覧表と一致")

    def _place(self, release: Release, manifest: Manifest, target: str) -> None:
        folder = Path(os.path.abspath(self._area.versions_folder / release.name))
        length = len(str(folder)) + 1 + manifest.targets[target].longest_path
        limit = self._machine.path_limit
        if limit and length > limit:
            raise problems.path_too_long(self._area.root, length, limit)
        self._report.found("一時領域", OK, str(self._area.root))

    def _space(self, manifest: Manifest, target: str, ready: Version | None) -> None:
        if ready:
            return
        needed = manifest.targets[target].needed_bytes
        free = self._machine.free_bytes(self._area.root)
        if free < needed:
            raise problems.not_enough_space(self._area.root, needed, free)
        result = OK if self._machine.simulated_free is None else SIMULATED
        self._report.found("空き容量", result, f"{problems.size(free)}（必要な量の見込みは {problems.size(needed)}）")

    def _rest(self) -> None:
        """足りなくても、復元は続けられるもの。"""
        if self._kit.models.is_dir():
            self._report.found("モデルの場所", OK, f"{self._kit.models}（あることだけを確かめ、中は見ない）")
        else:
            self._report.found("モデルの場所", NOTE, f"{self._kit.models} がない。復元には使わないため、作らずに続ける")
        if self._rehearsal:
            self._report.found("GPU", SIMULATED, "NVIDIA A40（46,068 MiB）として表示する。実物は確かめていない")
        else:
            self._report.found("GPU", UNKNOWN, "復元には使わないため、確かめていない。nvidia-smi などで、別に確かめる")
