@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ERRORLEVEL="
"%SystemRoot%\System32\chcp.com" 65001 >nul 2>&1
if not exist "%~dp0resources\sidecar\shiliao-sidecar.exe" goto missing
echo 正在为当前用户安装水渠 Codex 插件。安装不会新增资料库授权。
"%~dp0resources\sidecar\shiliao-sidecar.exe" --codex-plugin install
set "result=%ERRORLEVEL%"
if not "%result%"=="0" goto failed
echo 水渠插件安装成功。请保留整个便携目录，重新启动 Codex 后使用。
goto finish
:missing
set "result=2"
echo 找不到随包后端。请完整解压水渠便携包，再双击安装。
goto finish
:failed
echo 安装未完成，退出码 %result%。请核对上方提示和 README-TRIAL.md。
:finish
pause
exit /b %result%
