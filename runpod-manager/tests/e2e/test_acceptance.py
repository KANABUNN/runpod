"""合格条件 T01〜T08 と、依頼書第2節の6つの場面を、実際のChromeで確かめる。"""

import json
import subprocess
import sys
import time
import unittest
import zipfile
from pathlib import Path

import runpod_manager
from tests.e2e.screen import ROUTES, AppServer, BrowserTest

SAMPLES = Path(runpod_manager.__file__).parent / "demo_data"
DEMO = "デモ・実機未接続"
CONTINUES = "利用料金は続きます"


class T01Offline(BrowserTest):
    def test_every_page_opens_as_demo(self) -> None:
        """T01：認証情報もGPUの設定もなしで起動し、全画面が「デモ・実機未接続」と分かる"""
        screen = self.screen
        for route in ROUTES:
            with self.subTest(page=ROUTES[route]):
                screen.open(route)
                screen.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                strip = screen.page.evaluate(
                    "(() => { const box = document.querySelector('.strip strong').getBoundingClientRect();"
                    " const hit = document.elementFromPoint(box.left + 5, box.top + 5);"
                    " return { top: box.top, shown: hit?.innerText ?? '' }; })()"
                )
                # いちばん下まで送っても、上に残って見えている
                self.assertIn(DEMO, strip["shown"])
                self.assertGreaterEqual(strip["top"], 0)
                self.assertIn("デモ", screen.page.evaluate("document.title"))
        # 画面の部品が、すべてこのPCから届いている
        loaded = [request["url"] for request in screen.requests]
        self.assertGreater(len(loaded), 20)

    @unittest.skipUnless(sys.platform == "win32", "Windows用の確認")
    def test_server_process_talks_only_to_this_pc(self) -> None:
        """T01：管理画面のプロセスが、127.0.0.1 以外と通信していない"""
        self.screen.open("ai/chat")
        table = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, check=True, errors="replace"
        ).stdout
        rows = [line.split() for line in table.splitlines()]
        mine = [row for row in rows if row and row[-1] == str(self.server.process.pid)]
        self.assertTrue(mine)
        for row in mine:
            self.assertTrue(row[1].startswith("127.0.0.1:"), row)
            self.assertTrue(row[2].startswith(("127.0.0.1:", "0.0.0.0:0")), row)


class T02StartAndSwitch(BrowserTest):
    def test_rapid_clicks_and_switch(self) -> None:
        """T02：連打しても1回だけ起動。戻ると会話を維持。切替は解放後に画像AIだけが利用可能"""
        screen = self.screen
        screen.act("start-chat", times=8)
        screen.see("「会話・画像認識」を起動しています")
        screen.see("会話画面を開く", timeout=20)
        starts = [e for e in screen.logs if e["operation"] == "起動" and e["result"] == "started"]
        self.assertEqual(len(starts), 1)

        screen.act("start-image")
        dialog = screen.text("dialog")
        self.assertIn("「画像生成・編集」へ切り替えますか？", dialog)
        self.assertIn("「会話・画像認識」を終了し", dialog)
        self.assertIn(CONTINUES, dialog)
        screen.button("戻る")
        screen.gone("dialog")
        screen.go("AI一覧")
        time.sleep(1.5)
        self.assertEqual(screen.ai_states["会話・画像認識"], "利用可能")
        self.assertEqual(screen.ai_states["画像生成・編集"], "停止中")

        screen.act("start-image")
        screen.act("confirm-switch", times=3)
        seen = []
        end = time.monotonic() + 25
        while time.monotonic() < end:
            state = screen.state
            usable = [name for name, label in screen.ai_states.items() if label in ("利用可能", "処理中")]
            self.assertLessEqual(len(usable), 1)
            stage = next((s["label"] for s in (state["operation"] or {}).get("stages", []) if s["status"] == "active"), None)
            if stage and stage not in seen:
                seen.append(stage)
            if state["operation"] is None and "画像生成・編集" in usable:
                break
            time.sleep(0.1)
        self.assertEqual(
            screen.ai_states,
            {name: "利用可能" if name == "画像生成・編集" else "停止中" for name in screen.ai_states},
        )
        self.assertLess(seen.index("VRAMの解放を確認"), len(seen) - 1)
        starts = [e["target"] for e in screen.logs if e["result"] == "started"]
        self.assertEqual(len(starts), 2, starts)


class T03Reservation(BrowserTest):
    def test_cancelled_reservation(self) -> None:
        """T03：処理を中断せず、予約を取り消すと完了後も切り替わらない"""
        screen = self.screen
        screen.prepare("T03")
        screen.open("ai/image")
        screen.type("#image-prompt", "夕焼けの海と灯台")
        screen.act("submit-image")
        screen.see("画像生成「夕焼けの海と灯台」", ".results")

        screen.go("AI一覧")
        screen.act("start-tts")
        dialog = screen.text("dialog")
        self.assertIn("「画像生成・編集」は処理中です", dialog)
        self.assertIn("実行中の処理は中断しません", dialog)
        screen.act("confirm-wait")
        screen.see("「音声読み上げ」への切替を予約中")
        self.assertEqual(screen.ai_states["画像生成・編集"], "処理中")

        screen.act("cancel-reservation")
        screen.gone(".banner-info")
        self.assertEqual(screen.ai_states["画像生成・編集"], "処理中")
        screen.act("hold-jobs")
        screen.page.wait("document.querySelector('.ai-row-current .badge')?.innerText.trim() === '利用可能'")
        time.sleep(4)
        self.assertEqual(screen.ai_states["画像生成・編集"], "利用可能")
        self.assertEqual(screen.ai_states["音声読み上げ"], "停止中")
        self.assertEqual([j["status"] for j in screen.state["jobs"]], ["done"])


class T04Failures(BrowserTest):
    def assert_not_misleading(self) -> None:
        """失敗している間に、使える・止まった・使っていない、と誤解させる表示がない。"""
        screen = self.screen
        self.assertNotIn("利用可能", screen.text(".status"))
        self.assertNotIn("停止済み", screen.text(".status"))
        self.assertFalse(screen.exists(".now a.button-primary"))

    def test_failures_and_recovery(self) -> None:
        """T04：VRAM解放失敗・起動失敗・監視切断のどれも、原因と対処が読め、ボタンで復帰できる"""
        screen = self.screen
        screen.prepare("T04")
        screen.open()

        # 1. VRAMの解放に失敗
        screen.act("fault-vram_release")
        screen.act("start-image")
        screen.act("confirm-switch")
        screen.see("失敗した段階：3/5 VRAMの解放を確認", timeout=20)
        failure = screen.text(".failure")
        for word in ("原因", "いまの状態", "対処", "VRAM_RELEASE_TIMEOUT"):
            self.assertIn(word, failure)
        self.assert_not_misleading()
        screen.go("AI一覧")
        self.assertEqual(screen.ai_states["会話・画像認識"], "エラー")
        self.assertEqual(screen.ai_states["画像生成・編集"], "停止中")
        screen.click(".failure summary")
        self.assertIn("nvidia-smi", screen.text(".failure pre"))
        screen.button("再試行して「画像生成・編集」を起動")
        screen.gone(".failure")
        screen.page.wait("document.querySelector('.ai-row-current .badge')?.innerText.trim() === '利用可能'")
        self.assertEqual(screen.ai_states["画像生成・編集"], "利用可能")
        self.assertEqual(screen.ai_states["会話・画像認識"], "停止中")

        # 2. 起動の途中で異常終了
        screen.act("fault-start_crash")
        screen.act("start-tts")
        screen.act("confirm-switch")
        screen.see("AI_START_CRASHED", timeout=20)
        self.assertEqual(screen.ai_states["音声読み上げ"], "エラー")
        self.assert_not_misleading()
        screen.act("recover-retry")
        screen.page.wait("document.querySelector('.ai-row-current .badge')?.innerText.trim() === '利用可能'")
        self.assertEqual(screen.ai_states["音声読み上げ"], "利用可能")

        # 3. 監視の切断
        screen.act("disconnect")
        screen.see("MONITOR_LOST")
        self.assertEqual(set(screen.ai_states.values()), {"不明"})
        self.assertIn("状態不明", screen.text(".status-pod"))
        self.assertIn("課金 継続の可能性", screen.text(".mini-meter"))
        screen.go("ホーム")
        self.assertEqual(screen.texts(".tile-value"), ["不明"] * 5)
        self.assert_not_misleading()
        screen.act("recover-reconnect")
        screen.gone(".failure")
        self.assertIn("稼働中", screen.text(".status-pod"))
        self.assertIn("利用可能", screen.text(".status-ai"))


class T05Billing(BrowserTest):
    def test_cost_over_reload_and_stop(self) -> None:
        """T05：30分で0.30、AI終了と再読み込み後の10分で0.40、Pod停止後の10分でも0.40"""
        screen = self.screen
        screen.prepare("T05")
        screen.open()
        amount = lambda: screen.text(".billing-amount .digits")  # noqa: E731
        self.assertEqual(amount(), "0.00")
        screen.act("advance-30")
        screen.see("0.30", ".billing-amount")
        self.assertIn("30分", screen.text(".billing-list"))

        screen.act("end-ai")
        self.assertIn(CONTINUES, screen.text("dialog"))
        screen.act("confirm-end")
        screen.see("起動中のAIはありません")
        self.assertIn("課金 継続中", screen.text(".billing-lamp"))
        self.assertIn("Podは稼働中です。利用料金は続きます。", screen.text(".now"))
        screen.reload()
        self.assertEqual(amount(), "0.30")
        screen.tools()
        screen.act("advance-10")
        screen.see("0.40", ".billing-amount")

        screen.act("stop-pod")
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")
        self.assertIn("加算 停止", screen.text(".billing-lamp"))
        self.assertEqual(amount(), "0.40")
        screen.act("advance-10")
        time.sleep(1.5)
        self.assertEqual(amount(), "0.40")
        self.assertIn("40分", screen.text(".billing-list"))


class T06Idle(BrowserTest):
    def phase(self) -> str:
        return self.screen.state["idle"]["phase"]

    def test_holds_notice_cancel_and_stop(self) -> None:
        """T06：処理中・未保存・状態不明では保留。通常待機では予告が出て、取消も模擬停止もできる"""
        screen = self.screen
        screen.prepare("T06")
        # 処理中
        screen.open("ai/image")
        screen.type("#image-prompt", "雪の町並み")
        screen.act("submit-image")
        screen.see("処理中", ".results")
        screen.go("ホーム")
        screen.act("advance-notice")
        screen.see("期限を過ぎましたが、停止していません。")
        self.assertIn("処理中の作業が1件あります", screen.text(".hold-list"))
        # 未保存
        screen.act("hold-jobs")
        screen.page.wait("document.querySelector('.hold-list')?.innerText.includes('未保存')")
        self.assertNotIn("処理中の作業", screen.text(".hold-list"))
        self.assertIn("期限を過ぎましたが、停止していません。", screen.text())
        self.assertIn("稼働中", screen.text(".status-pod"))
        # 状態不明
        screen.open("ai/image")
        screen.act("save-file")
        screen.see("手元に保存済み", ".results")
        self.assertEqual(self.phase(), "counting")
        screen.act("disconnect")
        screen.act("advance-notice")
        screen.go("ホーム")
        screen.see("期限を過ぎましたが、停止していません。")
        self.assertIn("Podの状態を確認できません", screen.text(".hold-list"))
        self.assertIn("状態不明", screen.text(".status-pod"))
        screen.act("recover-reconnect")
        screen.gone(".failure")
        self.assertEqual(self.phase(), "counting")
        # 通常の待機：予告 → 取消
        screen.act("advance-notice")
        screen.see("操作がないため、まもなくPodを停止します")
        self.assertIn("停止まで", screen.page.evaluate("document.title"))
        screen.act("idle-cancel")
        screen.gone(".banner-warn")
        self.assertEqual(self.phase(), "counting")
        # 通常の待機：予告 → 延長
        screen.act("advance-notice")
        screen.act("idle-extend")
        screen.gone(".banner-warn")
        screen.see("延長中")
        # 通常の待機：予告 → 模擬停止
        screen.act("advance-notice")
        screen.see("操作がないため、まもなくPodを停止します")
        screen.act("advance-stop")
        screen.see("Podは停止済みです")
        self.assertIn("加算 停止", screen.text(".billing-lamp"))


class FileTest(BrowserTest):
    """日本語の名前のファイルを選び、結果を手元のフォルダーへ保存する試験。"""

    MARK = "この中身は送信されないはずです"

    def setUp(self) -> None:
        super().setUp()
        self.downloads = self.folder / self._testMethodName
        self.downloads.mkdir()
        self.screen.page.downloads_to(self.downloads)

    def _finish(self) -> None:
        sent = [r.get("postData", "") for r in self.screen.requests if r["method"] == "POST"]
        super()._finish()
        self.assertFalse(any(self.MARK in body for body in sent), "ファイルの中身を送信しています")
        self.assertTrue(all(len(body) < 2_000 for body in sent), "大きなデータを送信しています")

    def make_file(self, name: str, sample: str | None = None) -> Path:
        """送信されたら分かる印を入れたファイルを作る。`sample` は中身に使う見本。"""
        path = self.folder / name
        data = (SAMPLES / sample).read_bytes() if sample else b""
        path.write_bytes(data + self.MARK.encode("utf-8"))
        return path

    def wait_download(self, suffix: str) -> Path:
        for _ in range(100):
            done = [p for p in self.downloads.iterdir() if p.suffix == suffix]
            if done and done[0].stat().st_size:
                return done[0]
            time.sleep(0.05)
        raise AssertionError(f"{suffix} が保存されません：{list(self.downloads.iterdir())}")

    def start(self, service: str) -> None:
        """その用途の画面から起動する。別のAIが動いていれば確認して切り替える。"""
        screen = self.screen
        screen.open(f"ai/{service}")
        screen.act(f"start-{service}")
        if screen.exists("dialog"):
            screen.act("confirm-switch")
        screen.page.wait(
            "document.querySelector('.service-head .badge').innerText.trim() === '利用可能'", timeout=25
        )


class T07ChatAndVoice(FileTest):
    def test_chat(self) -> None:
        """T07：会話。日本語の会話と画像の添付ができ、会話履歴を保存できる"""
        screen, page = self.screen, self.screen.page
        self.start("chat")
        photo = self.make_file("旅行の写真　その①（海）.png", "images/landscape_2.png")
        page.set_files("#chat-images", [photo])
        screen.see(photo.name, ".attachments")
        screen.type("#chat-message", "この画像を説明してください。")
        page.press("Enter", ctrl=True)
        screen.see("会話AI デモ結果", ".messages")
        screen.see("定型文です。", ".messages")
        self.assertIn(photo.name, screen.text(".messages"))
        screen.act("save-file")
        screen.see("手元に保存済み", ".chat-history")
        self.assertIn("架空のデータです", self.wait_download(".md").read_text(encoding="utf-8"))

    def test_voice(self) -> None:
        """T07：音声読み上げ。本文・声質・話し方を選び、音声を再生・保存できる"""
        screen, page = self.screen, self.screen.page
        self.start("tts")
        screen.type("#tts-text", "本日はお越しいただき、ありがとうございます。")
        screen.click('input[name="tts-voice"][value="male_calm"]')
        screen.click('input[name="tts-style"][value="happy"]')
        screen.act("submit-tts")
        screen.see("デモ結果 読み上げ「本日はお越しいただき", ".results", timeout=20)
        page.wait("document.querySelector('.results audio').readyState >= 1")
        self.assertGreater(page.evaluate("document.querySelector('.results audio').duration"), 1)
        screen.act("save-file")
        self.assertTrue(self.wait_download(".wav").read_bytes().startswith(b"RIFF"))


# 画像が現れた瞬間（読み込み前）と読み込み後の、下にあるボタンの位置を記録する
_WATCH_IMAGE = """
window.places = new Promise((resolve) => {
  new MutationObserver((_, observer) => {
    const image = document.querySelector(%s);
    if (!image) return;
    observer.disconnect();
    const place = () => document.querySelector(%s).getBoundingClientRect().top + scrollY;
    const [loaded, before] = [image.complete, place()];
    image.addEventListener('load', () => requestAnimationFrame(() => resolve([loaded, before, place()])));
  }).observe(document.body, { childList: true, subtree: true });
});
null
"""


class T07Image(FileTest):
    def watch_image(self, image: str, button: str) -> None:
        self.screen.page.evaluate(_WATCH_IMAGE % (json.dumps(image), json.dumps(button)))

    def assert_button_stays(self) -> None:
        loaded, before, after = self.screen.page.evaluate("window.places")
        self.assertIs(loaded, False)
        self.assertEqual(before, after, "画像の読み込みで、下のボタンが動きました")

    def test_image(self) -> None:
        """T07：画像。手元の画像の編集と新規生成ができ、まとめてZIPで保存できる"""
        screen, page = self.screen, self.screen.page
        self.start("image")
        source = self.make_file("元の写真（修正前）.png", "images/portrait_1.png")
        screen.click('input[name="image-mode"][value="edit"]')
        self.watch_image(".source-file img", '[data-act="submit-image"]')
        page.set_files("#image-source", [source])
        self.assert_button_stays()
        screen.type("#image-instruction", "空を夕焼けにしてください。")
        self.watch_image(".results img", '.results [data-act="save-file"]')
        screen.act("submit-image")
        screen.see(f"デモ結果 画像編集「{source.name}」", ".results", timeout=25)
        self.assert_button_stays()
        screen.click('input[name="image-mode"][value="new"]')
        screen.type("#image-prompt", "山あいの駅")
        screen.act("submit-image")
        screen.see("デモ結果 画像生成「山あいの駅」", ".results", timeout=25)

        screen.go("ファイル")
        page.set_files("#pick-files", [self.make_file("議事録（最終版）.docx")])
        screen.see("議事録（最終版）.docx", ".files")
        screen.act("save-unsaved")
        page.wait("document.querySelector('[data-act=\"save-unsaved\"]').innerText.includes('0件')")
        with zipfile.ZipFile(self.wait_download(".zip")) as archive:
            names = archive.namelist()
        self.assertEqual(len(names), 2)
        self.assertTrue(all(name.startswith("デモ結果_") for name in names), names)
        self.assertNotIn("未保存", screen.texts(".files .badge"))


class T07MusicAndScore(FileTest):
    def test_music(self) -> None:
        """T07：楽曲。説明と歌詞から作り、再生・保存できる"""
        screen = self.screen
        self.start("music")
        screen.type("#music-description", "朝の散歩に合う曲")
        screen.type("#music-lyrics", "おはよう　ひかりのなかを")
        screen.act("submit-music")
        screen.see("デモ結果 楽曲「朝の散歩に合う曲」", ".results", timeout=25)
        screen.act("save-file")
        self.assertTrue(self.wait_download(".wav").read_bytes().startswith(b"RIFF"))

    def test_score(self) -> None:
        """T07：採譜。日本語の名前の音声を選び、譜面を表示・保存できる"""
        screen, page = self.screen, self.screen.page
        self.start("score")
        sound = self.make_file("録音 2026年1月「練習」.wav", "audio/voice_low.wav")
        page.set_files("#score-source", [sound])
        screen.see(sound.name, ".source")
        screen.act("submit-score")
        screen.see(f"デモ結果 採譜「{sound.name}」", ".results", timeout=20)
        self.assertGreater(page.evaluate("document.querySelectorAll('.score svg ellipse').length"), 20)
        screen.act("save-file")
        self.assertIn("score-partwise", self.wait_download(".musicxml").read_text(encoding="utf-8"))


class T07Logs(BrowserTest):
    def test_secrets_are_masked_in_logs(self) -> None:
        """T07：秘密情報を模した文字列は、ログの画面で伏せられる"""
        screen = self.screen
        screen.tools()
        screen.act("write-log")
        screen.see("伏せた箇所：4か所")
        screen.go("ログ・復旧")
        screen.click(".log summary")
        raw = screen.text(".log pre")
        self.assertEqual(raw.count("［伏せ字］"), 4)
        self.assertIn("max_tokens=4096", raw)
        for secret in ("demo-abc123def456", "hf_demo1234567890", "rpa_DEMO1234567890", "himitsu-no-aikotoba"):
            self.assertNotIn(secret, raw)
            self.assertNotIn(secret, json.dumps(screen.logs, ensure_ascii=False))


class Scenes(BrowserTest):
    def test_six_scenes_in_one_go(self) -> None:
        """第2節：6つの場面を、試験ツールを使わずに最初から最後まで通す"""
        screen, page = self.screen, self.screen.page
        # 1. 開いた直後
        self.assertIn(DEMO, screen.text(".strip"))
        self.assertIn("稼働中", screen.text(".status-pod"))
        self.assertEqual(screen.texts(".choice-note"), ["起動する"] * 5)
        self.assertIn("課金 継続中", screen.text(".billing-lamp"))
        # 2. 会話・画像認識
        screen.act("start-chat")
        screen.see("モデルを読み込み")
        screen.button("会話画面を開く", timeout=20)
        screen.type("#chat-message", "こんにちは。")
        screen.act("submit-chat")
        screen.see("定型文です。", ".messages")
        # 3. 画像生成・編集へ切り替え
        screen.go("ホーム")
        screen.act("start-image")
        screen.act("confirm-switch")
        screen.see("VRAMの解放を確認")
        screen.button("画像生成画面を開く", timeout=25)
        # 4. 処理中に別のAIを選ぶ
        screen.type("#image-prompt", "湖と山並み")
        screen.act("submit-image")
        screen.see("処理中", ".results")
        screen.go("ホーム")
        screen.act("start-music")
        self.assertIn("完了を待って切り替える", screen.text("dialog"))
        screen.button("戻る（切り替えない）")
        screen.gone("dialog")
        screen.see("処理中", ".status-ai")
        # 5. 保存して、AIを終了
        screen.button("画像生成画面を開く")
        screen.see("デモ結果 画像生成「湖と山並み」", ".results", timeout=25)
        page.downloads_to(self.folder)
        screen.act("save-file")
        screen.see("手元に保存済み", ".results")
        screen.go("ホーム")
        screen.act("end-ai")
        screen.act("confirm-end")
        screen.see("起動中のAIはありません")
        self.assertIn("Podは稼働中です。利用料金は続きます。", screen.text(".now"))
        # 6. Podの停止を試す（会話履歴が未保存で残っている）
        screen.act("stop-pod")
        dialog = screen.text("dialog")
        self.assertIn("会話履歴", dialog)
        self.assertIn("処理中・待ち・転送中のものはありません。", dialog)
        self.assertTrue(page.evaluate("document.querySelector('[data-act=\"confirm-stop\"]').disabled"))
        screen.act("save-all")
        screen.see("未保存の成果物 ありません。", "dialog")
        screen.act("confirm-stop")
        screen.see("Podは停止済みです")
        seconds = screen.state["billing"]["seconds"]
        time.sleep(2)
        self.assertEqual(screen.state["billing"]["seconds"], seconds)


# 模擬Podは必ず計測値を返す。実機で起こりうる「接続中に一部だけ読めない」状態を、
# 画面へ届く内容から値を抜いて作る
_DROP_READINGS = """
(() => {
  const real = window.fetch;
  window.fetch = async (...request) => {
    const response = await real(...request);
    if (request[0] !== 'api/state') return response;
    const state = await response.json();
    state.metrics.gpu = state.metrics.host = state.storage.temp_free_gb = null;
    return Response.json(state);
  };
})()
"""


class MissingReadings(BrowserTest):
    def test_missing_readings_are_unknown(self) -> None:
        """接続中に計測値だけを取得できないときは、0や空欄ではなく「不明」と示す"""
        screen = self.screen
        screen.tools("states")
        screen.act("preset-chat_ready")
        screen.see("利用可能", ".status-ai")
        self.assertNotIn("不明", screen.text(".column"))
        screen.page.evaluate(_DROP_READINGS)
        screen.see("計測値を取得できません", ".tiles")
        tiles = screen.texts(".tile")
        self.assertEqual(len(tiles), 5)
        for tile in tiles:
            with self.subTest(tile=tile):
                self.assertIn("不明", tile)
                self.assertNotRegex(tile, r"[0-9]|null|通常の範囲|停止")
        self.assertIn("稼働中", screen.text(".status-pod"))
        screen.go("ファイル")
        self.assertIn("不明", screen.text(".storage"))


class ServerLost(BrowserTest):
    def test_screen_while_the_server_is_down(self) -> None:
        """管理画面のサーバーが止まると、全画面で「不明」と示して操作を止め、起動し直すと自動で戻る"""
        screen, page = self.screen, self.screen.page
        screen.tools("states")
        screen.act("preset-idle_notice")
        screen.see("まもなくPodを停止します")
        self.server.stop()
        screen.see("管理画面サーバーに接続できません")
        for route, title in ROUTES.items():
            with self.subTest(page=title):
                page.evaluate(f"location.hash = '#/{route}'")
                page.wait(f"document.querySelector('#main h1')?.innerText === {json.dumps(title)}")
                shown = screen.text(".column")
                self.assertIn("Podの停止や課金の終了を意味するものではありません", shown)
                self.assertIn("状態不明", screen.text(".status-pod"))
                self.assertIn("課金 継続の可能性", screen.text(".mini-meter"))
                self.assertNotIn("まもなくPodを停止します", shown)
                self.assertNotIn("障害はありません", shown)
                usable = ".column button:enabled, .tool-fields :is(button, input, textarea):enabled"
                self.assertEqual(screen.texts(usable), [], "切れている間に押せるボタンがあります")

        # 同じ番号で起動し直すと、再読み込みしなくても操作できる
        type(self).server = AppServer(self.server.port)
        screen.gone(".banner-error")
        screen.go("ホーム")
        screen.see("起動中のAIはありません", ".now")
        screen.act("start-tts")
        screen.see("利用可能", ".status-ai")
        # 切れている間の通信エラーだけは、起きて当然なので除く
        page.events[:] = [e for e in page.events if "ERR_CONNECTION_REFUSED" not in json.dumps(e)]


if __name__ == "__main__":
    unittest.main()
