# 用法：pwsh -File tools\morning_check.ps1   （在该目录或任意位置运行）
# 作用：自动找到树莓派 → 拉 /api/v2/diagnostics → 打印人话结论
$ErrorActionPreference = 'Stop'
$candidates = @(
  $env:FINDY_PI_URL
  (Get-Content (Join-Path $env:APPDATA 'Findy\config.json') -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json).last_url
) | Where-Object { $_ }

# 从日志里再捞一次历史地址
$log = Join-Path $env:APPDATA 'Findy\desktop.log'
if (Test-Path $log) {
  $hit = Select-String -Path $log -Pattern 'http://\d+\.\d+\.\d+\.\d+:\d+' -AllMatches |
    ForEach-Object { $_.Matches.Value } | Select-Object -Last 1
  if ($hit) { $candidates += $hit }
}

# 局域网扫描兜底
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
  Where-Object { $_.IPAddress -notmatch '^(127|169\.254)\.' } |
  ForEach-Object { $_.IPAddress }
foreach ($ip in $ips) {
  $prefix = ($ip -split '\.')[0..2] -join '.'
  foreach ($host_ in 1..254) { $candidates += "http://$prefix.$host_:8765" }
}

$candidates = $candidates | Where-Object { $_ } | Select-Object -Unique
Write-Host "正在寻找 Findy 服务（$($candidates.Count) 个候选）…"
$url = $null
foreach ($c in $candidates) {
  try {
    $r = Invoke-RestMethod "$c/api/health" -TimeoutSec 2
    if ($r.ok) { $url = $c; break }
  } catch { }
}
if (-not $url) { Write-Host "没有找到 Findy 服务。请确认树莓派通电、并且和电脑在同一 Wi-Fi。" -ForegroundColor Red; exit 1 }
Write-Host "已找到：$url" -ForegroundColor Green

$d = Invoke-RestMethod "$url/api/v2/diagnostics" -TimeoutSec 20
$color = switch ($d.verdict) { 'ok' { 'Green' } 'warn' { 'Yellow' } default { 'Red' } }
Write-Host ""
Write-Host ("体检结论：" + $d.verdict.ToUpper()) -ForegroundColor $color
if ($d.problems) { $d.problems | ForEach-Object { Write-Host ("  ✗ " + $_) -ForegroundColor Red } }
if ($d.warnings) { $d.warnings | ForEach-Object { Write-Host ("  ! " + $_) -ForegroundColor Yellow } }
Write-Host ""
Write-Host ("最近 24 小时抓拍：" + $d.captures.last_24h + " 帧；最近 1 小时：" + $d.captures.last_1h + " 帧")
Write-Host ("最后一帧：" + $d.captures.minutes_since_last + " 分钟前；最大空档：" + $d.captures.max_gap_minutes_24h + " 分钟")
Write-Host ("记忆：观察 " + $d.memory.observations + " 条 / 物品 " + $d.memory.objects + " 件 / 24h 识别 " + $d.memory.vision_last_24h + " 次")
Write-Host ("流水线：失败 " + $d.pipeline.failed_captures + " / 待识别 " + $d.pipeline.queued_captures)
Write-Host ("机器：磁盘剩余 " + $d.machine.disk.free_gb + "GB（" + $d.machine.disk.used_percent + "% 已用）/ 温度 " + $d.machine.temperature_c + "C / 备份 " + $d.machine.backup_latest)
Write-Host ""
Write-Host "逐小时抓拍：" -ForegroundColor DarkGray
$d.captures.hourly_last_24h.PSObject.Properties | Sort-Object Name | ForEach-Object {
  $bar = '#' * [Math]::Min(60, [int]$_.Value)
  Write-Host ("  " + $_.Name + "  " + $_.Value.ToString().PadLeft(4) + "  " + $bar) -ForegroundColor DarkGray
}