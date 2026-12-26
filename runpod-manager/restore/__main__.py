"""`python restore.pyz 操作` または `python -m restore 操作` で動かす。"""

import sys

if sys.version_info < (3, 12):
    # ここより先は、古いPythonでは読み込めない
    sys.exit("Python 3.12 以上が必要です（見つかった版： " + ".".join(map(str, sys.version_info[:3])) + "）。")

from restore.cli import main

sys.exit(main(sys.argv[1:]))
