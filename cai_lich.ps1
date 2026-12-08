# Dat lich lay cham cong 09:00 va 18:00 moi ngay. Chay 1 lan bang PowerShell Administrator.
# Tai khoan SYSTEM: may chi can BAT. Lo gio thi chay bu khi may mo.
# Go lich:  Unregister-ScheduledTask -TaskName 'ZK Lay Cham Cong 9h 18h' -Confirm:$false
$ErrorActionPreference = 'Stop'
$dir = $PSScriptRoot

$action = New-ScheduledTaskAction -Execute "$dir\run_once.bat" -WorkingDirectory $dir
$t9  = New-ScheduledTaskTrigger -Daily -At 09:00
$t18 = New-ScheduledTaskTrigger -Daily -At 18:00
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest

Register-ScheduledTask -TaskName 'ZK Lay Cham Cong 9h 18h' -Action $action -Trigger @($t9, $t18) `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "Da dat lich 09:00 va 18:00, chay $dir\run_once.bat" -ForegroundColor Green
Read-Host 'Nhan Enter de dong'
