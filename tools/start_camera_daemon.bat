@echo off
rem Findy M2 dev-stage camera daemon: keeps the USB camera open under Python 3.11
rem (OpenCV videoio is broken under the project's Python 3.14) and serves raw
rem JPEG frames to the Findy server on 127.0.0.1:8791. Raw frames stay in RAM.
cd /d D:\Findyy
start "" /b D:\Anaconda3\python.exe D:\Findyy\tools\camera_daemon.py --index 1 --width 1280 --height 720 --fps 3 >> D:\Findyy\.tmp_store\camera_daemon.log 2>&1
exit /b 0