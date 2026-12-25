"""ログに残す前に、秘密情報らしい部分だけを伏せる。

伏せた箇所以外は1文字も変えない。伏せすぎると原文の意味が変わるため、
`max_tokens=4096` や `BOS token = 2` のような通常の記録には反応しない条件にしている。
"""

import re
from dataclasses import dataclass

MASK = "［伏せ字］"

_NOT_MASKED = r"(?!［伏せ字］)"

# 値の長さを問わず伏せる名前
_STRONG_NAMES = (
    r"password|passwd|passphrase|secret|credentials?|"
    r"api[_\- ]?key|access[_\-]?key|private[_\-]?key|client[_\-]?secret|"
    r"パスワード|パスフレーズ|暗証番号|秘密鍵|シークレット|"
    r"(?:API|ＡＰＩ|アクセス|認証)キー"
)

_VALUE = _NOT_MASKED + r"([^\s\"',;&、。]+)"

# それぞれ「残す部分」「伏せる部分」の2つのグループを持つ
_RULES: tuple[re.Pattern[str], ...] = (
    # 秘密鍵のブロック
    re.compile(
        r"()(-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z))",
        re.DOTALL,
    ),
    # https://user:password@host
    re.compile(r"(?<=://)()([^\s/@:]+:[^\s/@]+)(?=@)"),
    # Authorization: Bearer xxxx。方式の名前（Bearer など）は残す
    re.compile(
        r"(?i)(\bauthorization[\"']?\s*[:=]\s*[\"']?(?:(?:bearer|basic|token)[ \t]+)?)"
        r"(?!(?:bearer|basic|token)\b)" + _VALUE
    ),
    # Bearer xxxx。「Bearer authentication」のような文は伏せないよう、数字を含む値に限る
    re.compile(r"(?i)(\bbearer\s+)((?=[^\s\"',;]*\d)[A-Za-z0-9._~+/=\-]{8,})"),
    # 形式から分かるキー（Hugging Face、Runpod、GitHub、クラウド各社、JWTなど）
    re.compile(
        r"(?<![A-Za-z0-9_])()("
        r"sk-[A-Za-z0-9_\-]{8,}"
        r"|hf_(?:(?=[A-Za-z]*\d)[A-Za-z0-9]{8,}|[A-Za-z0-9]{16,})"
        r"|rpa_[A-Za-z0-9]{8,}"
        r"|gh[pousr]_[A-Za-z0-9]{16,}"
        r"|github_pat_[A-Za-z0-9_]{16,}"
        r"|xox[abprs]-[A-Za-z0-9\-]{8,}"
        r"|A[KS]IA[0-9A-Z]{12,}"
        r"|AIza[0-9A-Za-z_\-]{20,}"
        r"|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"
        r")"
    ),
    # password=xxxx、"api_key": "xxxx"、パスワード：xxxx
    re.compile(r"(?i)((?:" + _STRONG_NAMES + r")[\"']?\s*[:=：＝]\s*[\"']?)" + _VALUE),
    # pwd=xxxx。作業フォルダーを示す PWD=/opt/ai は伏せない
    re.compile(r"(?i)(\bpwd[\"']?\s*[:=]\s*[\"']?)(?![/~]|[A-Za-z]:\\)" + _VALUE),
    # 「パスワードは xxxx」。日本語の文は伏せず、半角の値だけを対象にする
    re.compile(r"(?i)((?:" + _STRONG_NAMES + r")は\s*[「\"']?)([!-~]{4,})"),
    # HF_TOKEN=xxxx、access_token: xxxx。短い値（トークンの番号など）は対象外
    re.compile(r"(?i)(token[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9._\-+/=]{12,})"),
)


@dataclass(frozen=True)
class Redacted:
    text: str
    count: int


def redact(text: str) -> Redacted:
    """秘密情報らしい部分を伏せた文字列と、伏せた箇所の数を返す。"""
    total = 0
    for rule in _RULES:
        text, hits = rule.subn(lambda m: m.group(1) + MASK, text)
        total += hits
    return Redacted(text, total)
