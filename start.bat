@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title 云策 FlowOps - 启动器
echo ============================================
echo   云策 FlowOps - 正在检查并启动服务
echo ============================================
echo.
netstat -ano | findstr /R /C:":5409 .*LISTENING" >nul
if errorlevel 1 (
  echo [1/2] 正在启动后端服务...
  start "YunCe Backend" "%~dp0run_backend.bat"
) else (
  echo [1/2] 后端已运行在 5409 端口。
)
echo 正在等待后端、数据库和后台任务就绪...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ok=$false; for($i=0;$i -lt 60;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:5409/health/ready' -TimeoutSec 2; if($r.StatusCode -eq 200){$ok=$true; break} } catch {}; Start-Sleep -Milliseconds 500 }; if(-not $ok){Write-Host '[失败] 后端在 30 秒内没有进入就绪状态，请查看后端窗口和 logs 目录。'; exit 1}"
if errorlevel 1 (
  echo.
  echo [失败] 后端未能就绪，请按上面的提示排查。
  echo.
  pause
  exit /b 1
)
echo [就绪] 后端、数据库和后台任务检查通过。
netstat -ano | findstr /R /C:":5173 .*LISTENING" >nul
if errorlevel 1 (
  echo [2/2] 正在启动前端界面...
  start "YunCe Frontend" "%~dp0run_frontend.bat"
) else (
  echo [2/2] 前端已运行在 5173 端口。
)
echo 正在等待前端界面就绪...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ok=$false; for($i=0;$i -lt 60;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:5173/' -TimeoutSec 2; if($r.StatusCode -eq 200){$ok=$true; break} } catch {}; Start-Sleep -Milliseconds 500 }; if(-not $ok){Write-Host '[失败] 前端在 30 秒内没有响应，请查看前端窗口的输出。'; exit 1}"
if errorlevel 1 (
  echo.
  echo [失败] 前端未能启动，请按上面的提示排查。
  echo.
  pause
  exit /b 1
)
echo [就绪] 前端界面已启动。
echo.
start "" "http://localhost:5173/"
echo 启动完成。使用期间请保持两个服务窗口打开。
echo 关闭本窗口不会停止服务；如需停止，请关闭后端和前端窗口。
ping -n 5 127.0.0.1 >nul
exit /b 0
