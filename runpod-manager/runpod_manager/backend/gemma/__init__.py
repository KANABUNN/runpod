"""Podの中で動く Gemma 4 31B IT（llama-server）への接続。

実モデル用の画面（--mode gemma）のときだけ読み込まれる。デモの起動では、このフォルダーの
どのファイルも読み込まない。
"""

from .backend import GemmaBackend
from .config import Config, rehearsal, standard

__all__ = ["Config", "GemmaBackend", "rehearsal", "standard"]
