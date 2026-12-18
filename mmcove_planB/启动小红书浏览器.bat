@echo off
chcp 65001 >nul
cd /d %~dp0
set CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe
if not exist "%CHROME%" set CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe
if not exist "%CHROME%" set CHROME=C:\Program Files\Microsoft\Edge\Application\msedge.exe
if not exist "%CHROME%" set CHROME=C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe
if not exist "%CHROME%" (
  echo [错误] 找不到 Chrome/Edge，请编辑本文件手动指定浏览器路径
  pause
  exit /b 1
)
echo 启动专用浏览器（带调试端口 9222，后台静默模式）...
start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\xhs_chrome" --window-position=-30000,-30000 --window-size=1340,950 "https://www.xiaohongshu.com"
echo.
echo 浏览器已在后台启动（窗口移到屏幕外，不占桌面）。
echo 第一次使用：需要登录一次小红书——双击任务栏里的 Chrome 图标把窗口调出来扫码，
echo 登录成功后不用管它。以后发布时代理会自动把窗口弹出来让你点「发布」。
echo.
echo 注意：这个 Chrome 进程保持运行即可（重启电脑后重新双击本文件）。
pause
