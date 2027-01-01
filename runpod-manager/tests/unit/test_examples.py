"""設定例（examples/）が、いまの復元処理でそのまま使えるか。"""

import json
import re
import shlex
import unittest
from pathlib import Path

from rehearsal.stage import PORTS
from restore import cli
from restore.japanese import LAB_DEFAULTS
from restore.kit import VOLUME, VOLUME_ID
from runpod_manager.web.appearance import THEMES

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def read(name: str) -> str:
    return (EXAMPLES / name).read_text(encoding="utf-8")


class Examples(unittest.TestCase):
    def test_pod_start(self) -> None:
        """起動時に呼ぶ例の指定は、復元処理がそのまま受け付ける。実際の動きは、復元の通し試験で確かめる"""
        script = read("pod-start.sh")
        values = dict(re.findall(r"^([A-Z_]+)=(\S+)$", script, re.MULTILINE))
        [command] = re.findall(r"^ *(sh (?:.*\\\n)*.*)", script, re.MULTILINE)
        command = command.replace("\\\n", "")
        while "$" in command:
            command = re.sub(r"\$([A-Z_]+)", lambda found: values[found.group(1)], command)
        words = shlex.split(command)
        self.assertEqual(words[:2], ["sh", "/workspace/setup/restore.sh"])
        options = cli._parse(words[2:])
        self.assertEqual((options.command, options.mode, options.rehearsal), ("start", "demo", False))
        # 案内のとおりに --mode gemma を加えても、そのまま受け付ける
        self.assertEqual(cli._parse([words[2], "--mode", "gemma", *words[3:]]).mode, "gemma")
        self.assertNotIn(b"\r", (EXAMPLES / "pod-start.sh").read_bytes())

    def test_files(self) -> None:
        """設定ファイルの例は、実際に作られるものと同じ形"""
        rehearsal, volume = json.loads(read("rehearsal.json")), json.loads(read(VOLUME))
        self.assertEqual(rehearsal, PORTS | {"volume_id": volume["volume_id"]})
        self.assertRegex(volume["volume_id"], VOLUME_ID)
        self.assertEqual(json.loads(read("jupyterlab-overrides.json")), LAB_DEFAULTS)
        self.assertIn(json.loads(read("appearance.json"))["theme"], THEMES)

    def test_all_are_explained(self) -> None:
        """すべての例を、READMEで説明している"""
        names = {path.name for path in EXAMPLES.iterdir()} - {"README.md"}
        self.assertEqual(names, set(re.findall(r"^\| \[([^\]]+)\]", read("README.md"), re.MULTILINE)))
