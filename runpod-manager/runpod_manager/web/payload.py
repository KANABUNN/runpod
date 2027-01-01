"""画面から届いた内容の検査。決めた項目と、決めた形だけを通す。"""

from typing import Any

from ..core.forms import InvalidInput

Payload = dict[str, Any]


def only(payload: Payload, *allowed: str) -> None:
    if set(payload) - set(allowed):
        raise InvalidInput("対応していない項目が含まれています。")


def choice(payload: Payload, key: str, choices: Any) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or value not in choices:
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def flag(payload: Payload, key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def text(payload: Payload, key: str, limit: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def whole_number(payload: Payload, key: str) -> int:
    value = payload.get(key)
    if type(value) is not int:  # True と False も、数として扱わない
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def file_versions(payload: Payload, key: str) -> list[tuple[str, int]]:
    """ファイルのIDと版の組の一覧。"""
    value = payload.get(key)
    if (
        not isinstance(value, list)
        or len(value) > 500
        or not all(isinstance(item, dict) and set(item) == {"id", "version"} for item in value)
        or not all(isinstance(item["id"], str) and len(item["id"]) <= 64 for item in value)
        or not all(type(item["version"]) is int for item in value)
    ):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return [(item["id"], item["version"]) for item in value]


def file_ids(payload: Payload, key: str) -> list[str]:
    value = payload.get(key)
    if (
        not isinstance(value, list)
        or len(value) > 500
        or not all(isinstance(item, str) and len(item) <= 64 for item in value)
    ):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value
