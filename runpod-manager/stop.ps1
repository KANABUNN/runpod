# 起動中の管理画面を終了する。start.ps1 で番号を変えたときは、同じ -Port を付ける。
param([ValidateRange(1024, 65535)][int]$Port = 8790)

& "$PSScriptRoot\start.ps1" -Port $Port -Stop
exit $LASTEXITCODE
