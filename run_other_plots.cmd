@echo off
setlocal
if "%~1"=="" (
    echo Usage: run_other_plots.cmd MODEL
    exit /b 2
)

set "NEST_PYTHON=%~dp0.venv\Scripts\python.exe"
set "NEST_WORKFLOW=%~dp0nest_workflow.py"

"%NEST_PYTHON%" "%NEST_WORKFLOW%" NEST--21-564 --phase all --title "Mut, 3 km north" --model "%~1"
set "NEST_MUT_STATUS=%errorlevel%"
"%NEST_PYTHON%" "%NEST_WORKFLOW%" NEST-17-611 --phase all --title "Deir Mawas, 4 km east" --model "%~1"
set "NEST_DEIR_MAWAS_STATUS=%errorlevel%"

if not "%NEST_MUT_STATUS%"=="0" echo NEST--21-564 failed with exit code %NEST_MUT_STATUS%.
if not "%NEST_DEIR_MAWAS_STATUS%"=="0" echo NEST-17-611 failed with exit code %NEST_DEIR_MAWAS_STATUS%.
if not "%NEST_MUT_STATUS%"=="0" exit /b 1
if not "%NEST_DEIR_MAWAS_STATUS%"=="0" exit /b 1
