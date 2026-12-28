@echo off
rem Windows kurulum dosyasini (output\superbackup-setup.exe) uretir. Bu klasorde cift tiklayarak ya da
rem komut isteminde "build.bat" yazarak calistir. Gerekenler: Python ve Inno Setup (6 ya da 7).
cd /d "%~dp0"
rem Surum: service\service.py'deki VERSION (yeni surumde once onu artir). Imza anahtari: %USERPROFILE%\bykup-release\release_key.pem
for /f "delims=" %%V in ('python "%~dp0..\..\tools\release_sign.py" version "%~dp0..\service\service.py"') do set "VER=%%V"
if not defined VER goto :error

echo [1/4] Installing Python packages...
python -m pip install -q -r "%~dp0..\requirements.txt" || goto :error
rem SuperBackup ikonu (build\superbackup.ico): kurulum dosyasi, servis ve tepsi programi ayni ikonu kullanir
python "%~dp0make_icon.py" || goto :error

echo [2/4] Compiling the service (Nuitka; the first time takes long)...
rem Once hedef turlerinin listesi (targets\__init__.py) klasorlere bakilip yazilir: derlenmis servis klasore bakamaz
python "%~dp0make_target_list.py" || goto :error
rem Servis Nuitka ile C'ye cevrilip derlenir: makineye .py dosyasi gitmez. Hedef turleri (targets) programin icinde.
rem Gereken: Visual Studio Build Tools ("Desktop development with C++"). Nuitka eksik bir sey indirmek isterse kendisi indirir.
python -m nuitka --standalone --assume-yes-for-downloads ^
  --output-dir=build\nuitka --output-filename=superbackup-service.exe ^
  --windows-icon-from-ico=build\superbackup.ico ^
  --include-package=targets --include-module=win32timezone --include-module=local_watch ^
  --company-name=SuperBackup --product-name="SuperBackup Service" ^
  --file-version=%VER% --product-version=%VER% --file-description="SuperBackup Service" ^
  "%~dp0..\service\service.py" || goto :error

echo [3/4] Compiling the tray icon (Nuitka)...
rem Saatin yanindaki SuperBackup ikonu (About, Remove): her kullanicinin oturumunda calisir. Konsol penceresi acilmaz.
python -m nuitka --standalone --assume-yes-for-downloads ^
  --enable-plugin=tk-inter --windows-console-mode=disable ^
  --output-dir=build\nuitka --output-filename=superbackup-tray.exe ^
  --windows-icon-from-ico=build\superbackup.ico ^
  --company-name=SuperBackup --product-name="SuperBackup" ^
  --file-version=%VER% --product-version=%VER% --file-description="SuperBackup" ^
  "%~dp0..\tray\tray.py" || goto :error

echo [4/4] Building the installer (Inno Setup)...
rem Inno Setup herkes icin kurulduysa Program Files'ta, "sadece benim icin" kurulduysa kullanici klasorunde
set "ISCC="
for %%D in ("%ProgramFiles(x86)%" "%ProgramFiles%" "%LOCALAPPDATA%\Programs") do (
  for %%V in (6 7) do (
    if exist "%%~D\Inno Setup %%V\ISCC.exe" set "ISCC=%%~D\Inno Setup %%V\ISCC.exe"
  )
)
if not defined ISCC (
  echo Inno Setup not found. Download and install it from https://jrsoftware.org/isdl.php, then run build.bat again.
  goto :error
)
"%ISCC%" /Q /DAppVersion=%VER% superbackup-setup.iss || goto :error

rem Imza (otomatik guncelleme): anahtar yoksa uyari verir, kurulum dosyasi yine olusur
python "%~dp0..\..\tools\release_sign.py" sign windows "%~dp0output\superbackup-setup.exe" "%~dp0..\service\service.py"

echo.
echo Done: %~dp0output\superbackup-setup.exe (version %VER%)
echo Copy superbackup-setup.exe and superbackup-setup.exe.sig.json to the server's downloads\ folder.
pause
exit /b 0

:error
echo.
echo ERROR: see the message above.
pause
exit /b 1