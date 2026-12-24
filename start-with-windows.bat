@echo off
rem Makes Tidbit run quietly in the background whenever you sign in to Windows.
rem To undo: press Win+R, open shell:startup, and delete the Tidbit shortcut.
cd /d "%~dp0"
set "APP=%~dp0"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $py=(& python -c 'import sys; print(sys.executable)'); $pyw=Join-Path (Split-Path $py) 'pythonw.exe'; if(-not (Test-Path $pyw)){throw 'pythonw.exe was not found next to python.exe'}; $link=Join-Path ([Environment]::GetFolderPath('Startup')) 'Tidbit.lnk'; $s=(New-Object -ComObject WScript.Shell).CreateShortcut($link); $s.TargetPath=$pyw; $s.Arguments='server.py'; $s.WorkingDirectory=$env:APP.TrimEnd('\'); $s.Save(); Start-Process $link; Write-Host 'Done. Tidbit is running and will start with Windows.'; Write-Host 'Set your browser home page to http://localhost:5178'"
pause
