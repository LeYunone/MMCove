@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo  闲鱼发货机器人（每 2 分钟轮询，自动发货）
echo  流程：扫待发货订单 → IM 自动发链接+提取码
echo        → 自动确认发货 → 销售入台账
echo  停止：窗口里按 Ctrl+C
echo ============================================
python goods.py orders --loop
pause
