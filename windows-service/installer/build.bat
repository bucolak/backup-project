@echo off
rem Windows kurulum dosyasini (output\superbackup-setup.exe) uretir. Bu klasorde cift tiklayarak ya da
rem komut isteminde "build.bat" yazarak calistir. Gerekenler: Python ve Inno Setup (6 ya da 7).
cd /d "%~dp0"

echo [1/4] Python paketleri kuruluyor...
python -m pip install -q -r "%~dp0..\requirements.txt" || goto :error
rem SuperBackup ikonu (build\superbackup.ico): kurulum dosyasi, servis ve tepsi programi ayni ikonu kullanir
python "%~dp0make_icon.py" || goto :error

echo [2/4] Servis derleniyor (Nuitka; ilk seferde uzun surer)...
rem Once hedef turlerinin listesi (targets\__init__.py) klasorlere bakilip yazilir: derlenmis servis klasore bakamaz
python "%~dp0make_target_list.py" || goto :error
rem Servis Nuitka ile C'ye cevrilip derlenir: makineye .py dosyasi gitmez. Hedef turleri (targets) programin icinde.
rem Gereken: Visual Studio Build Tools ("Desktop development with C++"). Nuitka eksik bir sey indirmek isterse kendisi indirir.
python -m nuitka --standalone --assume-yes-for-downloads ^
  --output-dir=build\nuitka --output-filename=superbackup-service.exe ^
  --windows-icon-from-ico=build\superbackup.ico ^
  --include-package=targets --include-module=win32timezone ^
  --company-name=SuperBackup --product-name="SuperBackup Service" ^
  --file-version=1.0.0 --product-version=1.0.0 --file-description="SuperBackup Service" ^
  "%~dp0..\service\service.py" || goto :error

echo [3/4] Tepsi ikonu derleniyor (Nuitka)...
rem Saatin yanindaki SuperBackup ikonu (About, Remove): her kullanicinin oturumunda calisir. Konsol penceresi acilmaz.
python -m nuitka --standalone --assume-yes-for-downloads ^
  --enable-plugin=tk-inter --windows-console-mode=disable ^
  --output-dir=build\nuitka --output-filename=superbackup-tray.exe ^
  --windows-icon-from-ico=build\superbackup.ico ^
  --company-name=SuperBackup --product-name="SuperBackup" ^
  --file-version=1.0.0 --product-version=1.0.0 --file-description="SuperBackup" ^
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
pause
exit /b 0

:error
echo.
echo HATA: yukaridaki mesaja bak.
pause
exit /b 1