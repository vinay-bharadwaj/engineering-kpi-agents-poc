@echo off
REM One-click refresh: pull live data, calculate KPIs, rebuild the dashboard,
REM let the agent update Jira, then open the dashboard.
call .venv\Scripts\activate
python collect.py || goto :error
python kpi.py || goto :error
python report.py || goto :error
python agent.py --apply || goto :error
start "" msedge "%cd%\report.html"
goto :eof

:error
echo.
echo Something failed above. The last good dashboard is still in report.html.
pause
