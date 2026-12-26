"""復元の予行演習。このPCの専用フォルダーだけで、Podの停止と作り直しを模擬する。

    <予行演習のフォルダー>/      初期値は .rehearsal
      rehearsal.json          識別番号とポート
      persistent/             永続領域（ボリューム）の代わり。setup と models を置く
      temporary/              一時領域（コンテナーのディスク）の代わり。reset で空にする

ここにあるのは手元での呼び出し方だけで、復元そのものは、一式に入っている restore.pyz が行う。
Podでも同じものを使う。
"""
