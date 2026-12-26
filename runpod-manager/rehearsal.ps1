# 日本語環境と管理画面の復元を、このPCの専用フォルダーだけで予行演習する。
# Podやボリュームには接続せず、課金も発生しない。インターネットを使うのは prepare だけ。
#
#   .\rehearsal.ps1 prepare   復元用の一式を準備する
#   .\rehearsal.ps1 start     復元して起動する
#   .\rehearsal.ps1 open      画面をChromeで開く
#   .\rehearsal.ps1 stop      終了する
#
# ほかの操作は .\rehearsal.ps1 --help で確かめられる。

$candidates = @(
    @{ Name = 'py'; Options = @('-3') },
    @{ Name = 'python'; Options = @() }
)
$python = $null
foreach ($candidate in $candidates) {
    if (-not (Get-Command $candidate.Name -ErrorAction SilentlyContinue)) { continue }
    # 1件だけの配列が文字列に変わらないよう、配列のまま受け取って渡す
    [string[]]$options = $candidate.Options
    & $candidate.Name @options -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>$null
    if ($LASTEXITCODE -eq 0) {
        $python = $candidate
        break
    }
}
if (-not $python) {
    Write-Host 'Python 3.12 以上が見つかりません。' -ForegroundColor Red
    Write-Host 'https://www.python.org/downloads/ から導入し、PowerShellを開き直してから、もう一度実行してください。'
    exit 1
}

# --folder に書いた場所を、いまいるフォルダーから数えるため、移動せずに実行する
$before = $env:PYTHONPATH
$env:PYTHONPATH = $PSScriptRoot
try {
    & $python.Name @options -P -m rehearsal @args
    exit $LASTEXITCODE
}
finally {
    $env:PYTHONPATH = $before
}
