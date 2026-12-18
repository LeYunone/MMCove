@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo   PlanB 本地流水线（采集+加工+UI 全在本机）
echo   依赖：本机 Clash 已开（混合端口 7897）
echo ============================================
python novel_ui.py --port 8765
pause
