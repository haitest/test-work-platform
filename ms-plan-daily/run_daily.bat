@echo off
rem MeterSphere test plan daily report - scheduled shell (ASCII only, no Chinese)
rem Runs statistics for today, writes MD to reports\, logs to run.log
echo ==== run start %date% %time% ==== >> D:\qa_tools\ms-plan-daily\run.log
cd /d D:\qa_tools\ms-plan-daily\reports
D:\python\python.exe D:\qa_tools\ms-plan-daily\ms_plan_report_daily.py %* >> D:\qa_tools\ms-plan-daily\run.log 2>&1
echo ==== run end %time% exit=%errorlevel% ==== >> D:\qa_tools\ms-plan-daily\run.log
