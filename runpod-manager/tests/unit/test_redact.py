"""ログの伏せ字（合格条件 T07 の一部）。

例に使う値はすべて架空のもの。公開リポジトリの検査で本物と間違われないよう、
キーの形をした文字列は実行時につなぎ合わせて作る。
"""

import unittest

from runpod_manager.core.journal import Journal, LogResult
from runpod_manager.core.redact import MASK, redact
from tests.support import START, Demo

BODY = "a1B2c3D4e5F6g7H8i9J0"

# （元の文字列、伏せられるべき部分）
SECRETS = [
    (f"HF_TOKEN=hf_{BODY}", f"hf_{BODY}"),
    (f"token: hf_{BODY}", f"hf_{BODY}"),
    (f"RUNPOD_API_KEY=rpa_{BODY}", f"rpa_{BODY}"),
    (f"Authorization: Bearer {BODY}", BODY),
    ('{"authorization": "Basic dXNlcjpwYXNz"}', "dXNlcjpwYXNz"),
    (f"curl -H 'authorization: bearer {BODY}' http://127.0.0.1", BODY),
    ("password=himitsu", "himitsu"),
    ('"api_key": "short"', "short"),
    ("api-key = 12345", "12345"),
    ("パスワード：himitsu-no-aikotoba", "himitsu-no-aikotoba"),
    ("パスワードは abcd1234 です", "abcd1234"),
    ("暗証番号=0000", "0000"),
    ("DB_PASSWORD: 'qwerty'", "qwerty"),
    ("https://user:pass1234@example.invalid/path", "user:pass1234"),
    ("sk-" + BODY, "sk-" + BODY),
    ("gh" + "p_" + BODY, "gh" + "p_" + BODY),
    ("AK" + "IA" + "ABCDEFGH12345678", "AK" + "IA" + "ABCDEFGH12345678"),
    ("access_token=" + BODY, BODY),
    ("eyJ" + BODY + ".eyJ" + BODY + "." + BODY, "eyJ" + BODY),
    ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "MIIabc"),
]

# 1文字も変えてはいけない、ふつうの記録
ORDINARY = [
    "max_tokens=4096",
    "llm_load_print_meta: BOS token = 2 '<bos>'",
    "token count: 512",
    "Basic authentication is not configured",
    "Bearer authentication required",
    "HF_HUB_ENABLE_HF_TRANSFER=1 (hf_transfer)",
    "PWD=/opt/ai",
    "cwd: /workspace/models/gemma-4-31B-it-GGUF",
    "CUDA out of memory. Tried to allocate 2.50 GiB.",
    "パスワードを入力してください。",
    "秘密情報らしい文字列は伏せます。",
    "http://127.0.0.1:8790/api/state",
    "AI_START_TIMEOUT",
    "録音 その1（最終版）.wav",
]


class Redaction(unittest.TestCase):
    def test_secrets_are_masked(self) -> None:
        """秘密情報を模した文字列を伏せる"""
        for text, secret in SECRETS:
            with self.subTest(text=text[:24]):
                result = redact(text)
                self.assertNotIn(secret, result.text)
                self.assertIn(MASK, result.text)
                self.assertGreaterEqual(result.count, 1)

    def test_ordinary_text_is_untouched(self) -> None:
        """秘密情報でない記録は、1文字も変えない"""
        for text in ORDINARY:
            with self.subTest(text=text):
                self.assertEqual(redact(text).text, text)
                self.assertEqual(redact(text).count, 0)

    def test_surrounding_text_is_kept(self) -> None:
        """伏せた箇所の前後は、原文のまま残す"""
        result = redact("GET /v1 password=himitsu; status=401\n次の行")
        self.assertEqual(result.text, f"GET /v1 password={MASK}; status=401\n次の行")

    def test_masking_twice_changes_nothing(self) -> None:
        """伏せた後の文字列をもう一度通しても変わらない"""
        for text, _ in SECRETS:
            once = redact(text).text
            self.assertEqual(redact(once).text, once)


class JournalMasking(unittest.TestCase):
    def test_nothing_is_stored_before_masking(self) -> None:
        """記録のどの項目でも、保存する前に伏せる"""
        journal = Journal(lambda: START)
        secret = f"password={BODY}"
        entry = journal.add(
            secret, secret, LogResult.FAILED, secret, remedy=secret, code=secret, raw=secret
        )
        self.assertNotIn(BODY, repr(entry))
        self.assertEqual(entry.masked, 6)

    def test_log_api(self) -> None:
        """T07：画面へ渡すログに、伏せる前の値は含まれない"""
        demo = Demo()
        demo.run("demo/log", text="\n".join(text for text, _ in SECRETS))
        [entry] = demo.logs
        self.assertGreaterEqual(entry["masked"], len(SECRETS))
        for _, secret in SECRETS:
            self.assertNotIn(secret, entry["raw"])

    def test_secret_in_file_name(self) -> None:
        """ファイル名に含まれていた場合も、ログでは伏せる"""
        demo = Demo()
        demo.run("files/register", name=f"password={BODY}.txt", size=1)
        self.assertNotIn(BODY, repr(demo.api.logs()))

    def test_input_text_is_not_logged(self) -> None:
        """入力した文章そのものは、ログに残さない"""
        demo = Demo()
        demo.start("chat")
        demo.submit("chat", message="だれにも見せない文章です", images=[])
        demo.wait(10)
        self.assertNotIn("だれにも見せない", repr(demo.api.logs()))


if __name__ == "__main__":
    unittest.main()
