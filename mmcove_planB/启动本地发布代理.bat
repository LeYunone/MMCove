@echo off
chcp 65001 >nul
cd /d %~dp0
echo ==========================================================
echo   PlanB 本地发布代理（定时模式：全自动设定时发布，无需人工）
echo   前提：先用「启动小红书浏览器.bat」打开并登录（后台静默）
echo   目标：本机流水线 http://127.0.0.1:8765
echo ==========================================================
python xhs_publish.py agent --server-url http://127.0.0.1:8765 --user local --pass local --cdp on --interval 15 --schedule
pause
