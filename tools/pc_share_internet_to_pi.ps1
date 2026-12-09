# 用电脑网口直连树莓派（无需路由器、无需 Wi-Fi）
#
# 场景：Pi 连不上任何 Wi-Fi，但你有网线可以把 Pi 和电脑网口直连。
# 原理：Windows 的"Internet 连接共享(ICS)"把电脑的 Wi-Fi 网络共享给以太网口，
#       树莓派通过 DHCP 拿到 192.168.137.x，于是可以直接 SSH/访问 8765。
#
# 用法（右键"以管理员身份运行 PowerShell"）：
#   pwsh -File tools\pc_share_internet_to_pi.ps1
#   pwsh -File tools\pc_share_internet_to_pi.ps1 -Disable    # 用完恢复
#
# 前置：网线插好（Pi 网口 ↔ 电脑网口），Pi 已上电。

param(
  [switch]$Disable,
  [string]$EthernetAlias = "以太网",
  [string]$InternetAlias = ""
)

$ErrorActionPreference = "Stop"

function Get-Adapters {
  Get-NetAdapter | Where-Object { $_.Status -eq "Up" -or $_.Name -eq $EthernetAlias }
}

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Write-Host "请以管理员身份运行 PowerShell 再执行本脚本" -ForegroundColor Red
  exit 1
}

$eth = Get-NetAdapter -Name $EthernetAlias -ErrorAction SilentlyContinue
if (-not $eth) {
  Write-Host "找不到网卡「$EthernetAlias」，可用网卡：" -ForegroundColor Red
  Get-NetAdapter | Select-Object Name, InterfaceDescription, Status | Format-Table -AutoSize
  exit 1
}

if (-not $InternetAlias) {
  $up = Get-NetAdapter | Where-Object { $_.Status -eq "Up" -and $_.Name -ne $EthernetAlias -and $_.InterfaceDescription -match "Wi-?Fi|Wireless|WLAN" } | Select-Object -First 1
  if (-not $up) { $up = Get-NetAdapter | Where-Object { $_.Status -eq "Up" -and $_.Name -ne $EthernetAlias } | Select-Object -First 1 }
  if ($up) { $InternetAlias = $up.Name }
}

if (-not $InternetAlias) {
  Write-Host "找不到可共享的上网网卡（Wi-Fi 是否已连上？）" -ForegroundColor Red
  exit 1
}

Write-Host "上网网卡：$InternetAlias" -ForegroundColor Cyan
Write-Host "共享到：  $EthernetAlias（状态：$($eth.Status)）" -ForegroundColor Cyan
if ($eth.Status -ne "Up") {
  Write-Host "提示：网线可能没插好——树莓派网口的灯应该亮/闪" -ForegroundColor Yellow
}

# 通过 HNetCfg COM 启用/关闭 ICS
$netShare = New-Object -ComObject HNetCfg.HNetShare

function Get-Connection($name) {
  foreach ($conn in $netShare.EnumEveryConnection()) {
    $props = $netShare.NetConnectionProps($conn)
    if ($props.Name -eq $name) { return $conn }
  }
  return $null
}

if ($Disable) {
  $ethConn = Get-Connection $EthernetAlias
  if ($ethConn) {
    $cfg = $netShare.INetSharingConfigurationForINetConnection($ethConn)
    $cfg.DisableSharing()
    Write-Host "已关闭共享" -ForegroundColor Green
  }
  exit 0
}

$pubConn = Get-Connection $InternetAlias
$ethConn = Get-Connection $EthernetAlias
if (-not $pubConn -or -not $ethConn) { Write-Host "找不到连接对象" -ForegroundColor Red; exit 1 }

$pubCfg = $netShare.INetSharingConfigurationForINetConnection($pubConn)
$ethCfg = $netShare.INetSharingConfigurationForINetConnection($ethConn)
if ($pubCfg.SharingEnabled) { $pubCfg.DisableSharing() }
$ethCfg.EnableSharing(1)   # 1 = public（被共享的对外连接放在 public 侧）
$pubCfg.EnableSharing(0)   # 0 = private（上网网卡作为来源）
Write-Host "已开启共享：$InternetAlias -> $EthernetAlias（Pi 会拿到 192.168.137.x）" -ForegroundColor Green

Write-Host "等待树莓派通过 DHCP 拿地址（最多 60 秒）…"
$found = $null
for ($i = 1; $i -le 30; $i++) {
  foreach ($h in 2..254) {
    $ip = "192.168.137.$h"
    $client = New-Object System.Net.Sockets.TcpClient
    try {
      $iar = $client.BeginConnect($ip, 22, $null, $null)
      if ($iar.AsyncWaitHandle.WaitOne(60) -and $client.Connected) { $found = $ip; break }
    } catch {} finally { $client.Close() }
  }
  if ($found) { break }
  Start-Sleep -Seconds 2
}

if ($found) {
  Write-Host "找到树莓派：$found" -ForegroundColor Green
  Write-Host "SSH：ssh findy@$found" -ForegroundColor Green
  Write-Host "网页：http://${found}:8765" -ForegroundColor Green
} else {
  Write-Host "60 秒内没发现设备。检查：" -ForegroundColor Yellow
  Write-Host "  1) 网线是否插好（Pi 网口灯应亮）"
  Write-Host "  2) Pi 是否已开机（绿灯不规则闪）"
  Write-Host "  3) 运行 Get-NetAdapter 看「$EthernetAlias」是否 Up"
}