@echo off
chcp 65001 >nul
cd /d %~dp0
echo 启动发布代理（定时模式：全自动设平台官方定时发布，1 小时后自动执行）...
echo 日常使用保持本窗口开着即可；停止=关窗口或 Ctrl+C。
python xhs_publish.py agent --server-url https://auto.leyunone.com --user leyunone --pass a3201360 --cdp on --schedule
pause
