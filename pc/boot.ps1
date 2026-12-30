# 让 Windows 开了机、还没人登录的时候，也把 WSL 里的小助手拉起来（计划任务 xiaohei-boot）。桌面上那个 .cmd 双击开它，弹框点“是”。
# 要管理员的只有一条 schtasks。任务照旧用登录的这个人自己的身份跑，不记密码，权限不抬高；有人登录以后自动让给平时那套（run.sh）。
# 拆掉不用管理员：Unregister-ScheduledTask xiaohei-boot -Confirm:$false
#   -Check   只核对，不弹框、不装
# 下面的字符串里别用中文弯引号，PowerShell 会当成真引号
param([string]$Distro = "Ubuntu", [Parameter(Mandatory=$true)][string]$Linux, [switch]$Check)
$ErrorActionPreference = "Stop"
$name, $dir = "xiaohei-boot", "/home/$Linux/xiaohei"
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$wsl = "$env:ProgramFiles\WSL\wsl.exe"   # 写全这个：System32 里那个没人登录时叫不动（microsoft/WSL#9231）
$run = "-d $Distro -u $Linux --exec $dir/run.sh boot"
$seen, $log = "\\wsl.localhost\$Distro\home\$Linux\xiaohei\data\boot.txt", "\\wsl.localhost\$Distro\home\$Linux\xiaohei\data\boot-setup.txt"
$xml = Join-Path $env:TEMP "$name.xml"

function Say($text) { Write-Host $text; try { Add-Content -LiteralPath $log -Value ("{0:MM-dd HH:mm:ss} {1}" -f (Get-Date), $text) -Encoding UTF8 } catch {} }
function Done($text, $code) { Say $text; if (-not $Check) { Read-Host "按回车关掉" | Out-Null }; exit $code }

# 开机一分钟后来一次，以后每五分钟看一眼；还在跑就不重来，没有时间上限，用电池也跑
[IO.File]::WriteAllText($xml, @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>开了机还没人登录时，把 WSL 里小黑的小助手拉起来；有人登录就让给平时那套。</Description>
    <SecurityDescriptor>D:(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;$sid)</SecurityDescriptor>
  </RegistrationInfo>
  <Triggers><BootTrigger><Enabled>true</Enabled><Repetition><Interval>PT5M</Interval></Repetition><Delay>PT1M</Delay></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>$sid</UserId><LogonType>S4U</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>$wsl</Command><Arguments>$run</Arguments></Exec></Actions>
</Task>
"@, [Text.Encoding]::Unicode)
if (-not (Test-Path -LiteralPath $wsl)) { Done "没找到 $wsl，没装。跟小黑说一声。" 1 }
if ($Check) { Write-Host "写好了 $xml"; exit 0 }

Write-Host "马上弹一个框，点「是」。安全软件要是也问，点允许。"
try { $p = Start-Process "$env:SystemRoot\System32\schtasks.exe" "/Create /F /TN $name /XML `"$xml`"" -Verb RunAs -Wait -PassThru -WindowStyle Hidden }
catch { Done "没点「是」，什么都没动。想弄的时候再双击一次。" 1 }
Remove-Item -LiteralPath $xml
if ($p.ExitCode) { Done "没建成，代码 $($p.ExitCode)。跟小黑说一声。" 1 }
try {
    $t = Get-ScheduledTask -TaskName $name; $a = @($t.Actions)[0]
    if ("$($t.Principal.LogonType) $($t.Principal.RunLevel)" -ne "S4U Limited" -or $a.Execute -ne $wsl -or $a.Arguments -ne $run) { Done "建出来的跟我写的不一样，跟小黑说一声。" 1 }
    # 马上叫它一次。这会儿登录着，位子有人占，它看一眼就退；留下了时间，就是没桌面也叫得动
    $from = Get-Date; Start-ScheduledTask -TaskName $name
    foreach ($i in 1..60) { Start-Sleep 1; if ((Get-ScheduledTask -TaskName $name).State -ne "Running" -and (Get-ScheduledTaskInfo -TaskName $name).LastRunTime -ge $from.AddSeconds(-2)) { break } }
    $code = (Get-ScheduledTaskInfo -TaskName $name).LastTaskResult
    if ($code -eq 0 -and (Test-Path -LiteralPath $seen) -and (Get-Item -LiteralPath $seen).LastWriteTime -ge $from.AddSeconds(-60)) { Done "好了，试过叫得动。这个窗口可以关了。" 0 }
    Done "建好了，可是没叫动，代码 $code。跟小黑说一声。" 1
} catch { Done "建好了，核对的时候出了错：$($_.Exception.Message)。跟小黑说一声。" 1 }
