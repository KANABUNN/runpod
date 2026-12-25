# Runpod 統合管理画面（ローカル試作版・実機未接続）を起動する。
# 終了は、起動したウィンドウで Ctrl+C を押すか、別のウィンドウで .\stop.ps1 を実行する。
param(
    [ValidateRange(1024, 65535)][int]$Port = 8790,  # 画面を開くポート番号
    [switch]$NoOpen,                                # Chromeを自動で開かない
    [switch]$Stop                                   # 起動中の管理画面を終了する
)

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

$arguments = @('-m', 'runpod_manager', '--port', $Port)
if ($NoOpen) { $arguments += '--no-open' }
if ($Stop) { $arguments += '--stop' }

Push-Location $PSScriptRoot
try {
    & $python.Name @options @arguments
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
