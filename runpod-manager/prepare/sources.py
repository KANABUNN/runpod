"""取得元の固定表（sources.json）を読む。"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TABLE = Path(__file__).with_name("sources.json")


@dataclass(frozen=True)
class Item:
    """取得するファイル1つ。"""

    file: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Component:
    """一式に入るソフトやフォントの、名前と版とライセンス。"""

    name: str
    version: str
    license: str
    targets: tuple[str, ...]


@dataclass(frozen=True)
class Target:
    id: str
    label: str
    glibc: str | None


def _item(row: dict[str, Any]) -> Item:
    return Item(row["file"], row["url"], row["size"], row["sha256"])


class Sources:
    def __init__(self, table: dict[str, Any] | None = None) -> None:
        self._table = table or json.loads(TABLE.read_text(encoding="utf-8"))
        self.targets = {
            name: Target(name, row["label"], row.get("glibc")) for name, row in self._table["targets"].items()
        }

    def python(self, target: str) -> Item:
        [row] = [row for row in self._table["python"]["files"] if target in row["targets"]]
        return _item(row)

    @property
    def fonts(self) -> list[Item]:
        return [_item(row) for row in self._table["font"]["files"]]

    def packages(self, target: str) -> list[Item]:
        return [_item(row) for row in self._table["packages"] if target in row["targets"]]

    def items(self, targets: list[str]) -> list[Item]:
        """`targets` に必要なファイル。同じものは1度だけ。"""
        wanted = list(self.fonts)
        for target in targets:
            wanted += [self.python(target), *self.packages(target)]
        return sorted(set(wanted), key=lambda item: item.file)

    def components(self, targets: list[str]) -> list[Component]:
        python, font = self._table["python"], self._table["font"]
        found = [
            Component(python["name"], python["version"], python["license"], tuple(targets)),
            Component(font["name"], font["version"], font["license"], tuple(targets)),
        ]
        for row in self._table["packages"]:
            if used := tuple(target for target in targets if target in row["targets"]):
                found.append(Component(row["name"], row["version"], row["license"], used))
        return found
