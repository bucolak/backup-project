@echo off
rem Windows kurulum dosyasini (output\superbackup-setup.exe) uretir. Bu klasorde cift tiklayarak ya da
rem komut isteminde "build.bat" yazarak calistir. Gerekenler: Python ve Inno Setup (6 ya da 7).
cd /d "%~dp0"

echo [1/4] Python paketleri kuruluyor...
python -m pip install -q -r "%~dp0..\requirements.txt" || goto :error

echo [2/4] Ikon olusturuluyor...
python "%~dp0make_icon.py" || goto :error

echo [3/4] Servis derleniyor (Nuitka; ilk seferde uzun surer) ve tepsi programi exe'ye cevriliyor...
rem Servis Nuitka ile C'ye cevrilip derlenir: makineye .py dosyasi gitmez. Hedef turleri (targets) programin icinde.
rem Gereken: Visual Studio Build Tools ("Desktop development with C++"). Nuitka eksik bir sey indirmek isterse sorar.
python -m nuitka --standalone --assume-yes-for-downloads --msvc=latest ^
  --output-dir=build\nuitka --output-filename=superbackup-service.exe ^
  --include-package=targets --include-module=win32timezone ^
  --include-package-data=googleapiclient --include-package-data=certifi ^
  --windows-icon-from-ico=build\superbackup.ico ^
  --company-name=SuperBackup --product-name="SuperBackup Service" ^
  --file-version=1.0.0 --product-version=1.0.0 --file-description="SuperBackup Service" ^
  "%~dp0..\service\service.py" || goto :error
rem Tepsi programi: konsol penceresi acmadan calisir (--windowed)
python -m PyInstaller --noconfirm --clean --onedir --windowed --name superbackup-tray ^
  --icon "%~dp0build\superbackup.ico" ^
  --distpath build\dist --workpath build\work --specpath build ^
  --hidden-import pystray._win32 ^
  "%~dp0..\tray\tray.py" || goto :error

echo [4/4] Kurulum dosyasi derleniyor (Inno Setup)...
rem Inno Setup herkes icin kurulduysa Program Files'ta, "sadece benim icin" kurulduysa kullanici klasorunde
set "ISCC="
for %%D in ("%ProgramFiles(x86)%" "%ProgramFiles%" "%LOCALAPPDATA%\Programs") do (
  for %%V in (6 7) do (
    if exist "%%~D\Inno Setup %%V\ISCC.exe" set "ISCC=%%~D\Inno Setup %%V\ISCC.exe"
  )
)
if not defined ISCC (
  echo Inno Setup bulunamadi. https://jrsoftware.org/isdl.php adresinden indirip kur, sonra build.bat'i tekrar calistir.
  goto :error
)
"%ISCC%" /Q superbackup-setup.iss || goto :error

echo.
echo Hazir: %~dp0output\superbackup-setup.exe
echo Sunucuda downloads\ klasorune bu adla koy.
pause
exit /b 0

:error
echo.
echo HATA: yukaridaki mesaja bak.
pause
exit /b 1