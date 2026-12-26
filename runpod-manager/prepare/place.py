"""永続領域（または、その代わりのフォルダー）に一式を置く。

前からある版、設定、モデル、識別番号は上書きしない。新しい版は、番号を増やしたフォルダーに書く。
"""

import json
import re
import secrets
from datetime import datetime
from pathlib import Path

from restore import store
from restore.area import read_json
from restore.kit import MANIFEST, VOLUME, VOLUME_ID, Kit, Release
from restore.problems import Problem, original

from .bundle import VERSION, Bundle, entry_script

STAGE = "保存先の点検"
WRITE = "一式の書き込み"
_THEME = b'{"theme": "auto"}\n'
_README = Path(__file__).with_name("README.md")
_NUMBER = re.compile(r"(\d{4})-")


class Place:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._kit = Kit(root)

    # --- 保存先の点検 ---------------------------------------------------

    def open(self, *, new: bool) -> str:
        """保存先を確かめ、識別番号を返す。初めて使う場所には、目印を置く。"""
        if not self.root.is_dir():
            raise Problem(
                "PLACE_MISSING",
                STAGE,
                f"保存先のフォルダー {self.root} がありません。",
                (
                    "保存先の場所を確かめてください。手元のPCに新しく用意する場合は、先に空のフォルダーを作ってください。",
                    "ボリュームのマウント先が見つからない場合は、同じ名前のフォルダーを作らずに、接続を確かめてください。",
                ),
            )
        mark = self._kit.setup / VOLUME
        if mark.exists():
            found = (read_json(mark) or {}).get("volume_id")
            if not isinstance(found, str) or not VOLUME_ID.fullmatch(found):
                raise Problem(
                    "VOLUME_ID_BROKEN",
                    STAGE,
                    f"{mark} が壊れていて、識別番号を読み取れません。",
                    ("手元の控えにある volume.json を入れ直すか、別の新しいフォルダーを指定してください。",),
                )
            return found
        if not new and any(self.root.iterdir()):
            raise Problem(
                "PLACE_NOT_EMPTY",
                STAGE,
                f"{self.root} には、復元用の目印がなく、ほかのファイルがあります。",
                (
                    "指定した場所が正しいかを確かめてください。",
                    "この場所を初めて使う場合は、--new を付けて、もう一度実行してください。いまあるファイルは変えません。",
                ),
            )
        return self._create(mark)

    def _create(self, mark: Path) -> str:
        """番号は、別のボリュームと取り違えないための目印で、秘密の情報ではない。"""
        volume_id = "-".join(secrets.token_hex(2) for _ in range(3))
        with _writing():
            self._kit.setup.mkdir(exist_ok=True)
            text = {"volume_id": volume_id, "created_at": _now()}
            store.write_file(mark, (json.dumps(text, indent=1) + "\n").encode())
        return volume_id

    # --- 書き込み -------------------------------------------------------

    def add(self, bundle: Bundle) -> tuple[str, bool]:
        """新しい版として置く。同じ中身の版が壊れずに残っていれば、置かずにその名前を返す。"""
        releases = self._kit.releases()
        for release in releases:
            if self._is_same(release, bundle):
                return release.name, False
        numbers = [int(found.group(1)) for r in releases if (found := _NUMBER.match(r.name))]
        name = f"{max(numbers, default=0) + 1:04d}-{VERSION}"
        with _writing():
            self._kit.releases_folder.mkdir(exist_ok=True)
            files = {"restore.sh": entry_script(), **bundle.files, MANIFEST: bundle.manifest(name, _now())}
            store.write_folder(self._kit.releases_folder / name, files)
        return name, True

    def _is_same(self, release: Release, bundle: Bundle) -> bool:
        if release.checksums is None:
            return False
        try:
            if self._kit.manifest(release).content != bundle.content:
                return False
            return all(store.sha256(release.folder / name) == value for name, value in release.checksums.items())
        except (Problem, OSError):
            return False

    def add_common(self, volume_id: str) -> None:
        """版によらないもの。入口と手引きは新しくし、設定とモデルの場所は、なければ作るだけにする。"""
        guide = _README.read_text(encoding="utf-8").replace("{volume_id}", volume_id)
        manager, lab = self._kit.settings / "manager", self._kit.settings / "jupyterlab"
        with _writing():
            for path, data in (
                (self._kit.setup / "restore.sh", entry_script()),
                (self._kit.setup / "README.md", guide.encode()),
            ):
                if not path.exists() or path.read_bytes() != data:
                    store.write_file(path, data)
            for folder in (self._kit.models, manager, lab):
                folder.mkdir(parents=True, exist_ok=True)
            theme = manager / "appearance.json"
            if not theme.exists():
                store.write_file(theme, _THEME)

    def unfinished(self) -> list[str]:
        return [release.name for release in self._kit.releases() if release.checksums is None]


class _writing:
    """書き込みの失敗を、利用者に分かる説明に変える。"""

    def __enter__(self) -> None:
        pass

    def __exit__(self, kind: object, error: BaseException | None, trace: object) -> None:
        if isinstance(error, OSError):
            raise Problem(
                "WRITE_FAILED",
                WRITE,
                "保存先に書き込めませんでした。",
                (
                    "保存先の空き容量と、書き込みの権限を確かめて、もう一度実行してください。",
                    "途中まで書いた版は使われません。前からある版は、そのまま使えます。",
                ),
                raw=original(error),
            ) from None


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
