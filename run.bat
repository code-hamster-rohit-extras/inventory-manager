@echo off
cd /d "%~dp0"
echo Starting Inventory Manager (Stocks ^& Invoices)...
echo Open on this PC:  http://127.0.0.1:8000
echo Open on phone:    http://^<YOUR-PC-IP^>:8000  (same Wi-Fi)
echo.
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log
pause
