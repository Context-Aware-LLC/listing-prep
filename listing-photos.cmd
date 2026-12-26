@echo off
setlocal
rem Set COMFY_HOME to your ComfyUI folder to skip the search for a Comfy Desktop install.
if not defined COMFY_HOME for /d %%D in ("%LOCALAPPDATA%\ComfyUI\*") do if exist "%%D\ComfyUI\.venv\Scripts\pythonw.exe" set "COMFY_HOME=%%D\ComfyUI"
if not exist "%COMFY_HOME%\.venv\Scripts\pythonw.exe" (
    echo ComfyUI's Python was not found. Set COMFY_HOME to the folder that contains .venv
    pause
    exit /b 1
)
start "" "%COMFY_HOME%\.venv\Scripts\pythonw.exe" "%~dp0listing_photos.py" "%COMFY_HOME%"
