# 復元の設定例

識別番号は架空のものです。実際の番号は、準備のたびに自動で決まります。

| ファイル | 実際の置き場所 | 内容 |
|---|---|---|
| [pod-start.sh](pod-start.sh) | ボリュームの外で、Podの起動コマンドから呼べる場所 | Podの起動時に復元処理を呼ぶ例。呼べないときは、その理由を示す。Podを停止すると消えるものも知らせる。手元のDockerのコンテナーで動かしたもので、**実機では確かめていません** |
| [volume.json](volume.json) | `<永続領域>/setup/volume.json` | 保存先の識別番号。別のボリュームとの取り違えを防ぐ。`prepare` が作る |
| [appearance.json](appearance.json) | `<永続領域>/setup/settings/manager/appearance.json` | 管理画面の配色の選択（`auto`、`light`、`dark`）。画面で選ぶと書き換わる |
| [jupyterlab-overrides.json](jupyterlab-overrides.json) | `<一時領域>/versions/<版>/python/share/jupyter/lab/settings/overrides.json` | JupyterLabの表示言語の既定値と、外部への問い合わせの停止。復元のたびに自動で書かれる |
| [rehearsal.json](rehearsal.json) | `.rehearsal/rehearsal.json` | このPCでの予行演習に使う、識別番号とポート。`prepare` が作る |

どのファイルも、手で作る必要はありません。中身を確かめるときや、直すときの見本として使ってください。
