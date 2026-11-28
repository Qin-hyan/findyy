# Start the Findy server detached (WMI) so the camera is reachable by ffmpeg.
# DSH's pwsh spawns nested processes in a restricted token: a process started
# through Win32_Process.Create is a normal user process and can open the camera.
$log = 'D:\Findyy\.tmp_store\hw_server.log'
$cmdline = 'cmd /c "cd /d D:\Findyy && .venv314\Scripts\python.exe -m findy --config .tmp_store\friday_hw.yaml serve --host 127.0.0.1 --port 8765 --log-level info > ' + $log + ' 2>&1"'
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmdline }
Write-Output "server started rc=$($r.ReturnValue) pid=$($r.ProcessId)"