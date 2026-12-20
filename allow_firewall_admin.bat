@echo off
setlocal
title Qodora PhantomDroid - Allow Firewall (one time)

rem --- Self-elevate to Administrator (UAC prompt) ---
net session >nul 2>nul
if errorlevel 1 (
  echo Requesting Administrator permission...
  powershell -NoProfile -Command "Start-Process '%~f0' -Verb RunAs"
  exit /b
)

echo Adding Windows Firewall rule for Qodora PhantomDroid QR server...
netsh advfirewall firewall delete rule name="Qodora PhantomDroid QR" >nul 2>nul
netsh advfirewall firewall add rule name="Qodora PhantomDroid QR" dir=in action=allow protocol=TCP localport=8765-8774 profile=any
if errorlevel 1 (
  echo [X] Failed. Try: Windows Security ^> Firewall ^> Allow an app ^> Python ^> Private+Public tick.
) else (
  echo [OK] Firewall allowed. Phone can now open the QR page.
  echo      Go back to PhantomDroid, menu 38, generate a NEW QR and scan.
)
pause
