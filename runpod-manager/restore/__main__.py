"""`python restore.pyz 操作` または `python -m restore 操作` で動かす。

永続領域に書き込む2つの操作は、別の処理に分けてある。
    model     会話AIのモデルの準備。これだけが、外部と通信する
    release   PCから送った新しい版を加える
"""

import sys

if sys.version_info < (3, 12):
    # ここより先は、古いPythonでは読み込めない
    sys.exit("Python 3.12 以上が必要です（見つかった版： " + ".".join(map(str, sys.version_info[:3])) + "）。")

if sys.argv[1:2] == ["model"]:
    from model_setup.cli import main

    sys.exit(main(sys.argv[2:]))

if sys.argv[1:2] == ["release"]:
    from restore.release import main

    sys.exit(main(sys.argv[2:]))

from restore.cli import main

sys.exit(main(sys.argv[1:]))
