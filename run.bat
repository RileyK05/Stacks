@echo off
REM Run the Stacks desktop app in dev. Close the app window or press Ctrl+C here to stop.
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo No .venv found. See README "Build from source".
  exit /b 1
)
if not exist "node_modules" (
  echo Frontend deps missing. Run npm install in the repo root ^(npm workspaces^).
  exit /b 1
)

cd apps\desktop
call npm run desktop
