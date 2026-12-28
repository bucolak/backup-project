@echo off
rem Yarim kalan otomatik guncelleme (kurulum surerken bilgisayar kapandi): bilgisayar acilinca eski surum geri konur.
rem Kurulum bunu Gorev Zamanlayici'ya "acilista calis" (SYSTEM) olarak ekler. Linux'taki recover.sh'nin karsiligi.
rem Kurulum calisirken "installing" dosyasini yazar, bitince siler: bilgisayar acilirken kurulum calisiyor olamaz,
rem yani dosya duruyorsa kurulum yarida kalmistir. Saglam yedek SuperBackup.old'da (kurulumun basinda alinir).
setlocal
set "REC=%~dp0"
rem REC: ...\SuperBackup.recover\  ->  APP: ...\SuperBackup
set "APP=%REC:.recover\=%"
set "OLD=%APP%.old"
if not exist "%REC%installing" exit /b 0
if not exist "%OLD%\superbackup-service.exe" exit /b 0
net stop superbackup-service >nul 2>&1
rem Program dosyalari silinir (.json dosyalari kalir), yedek geri konur
for /d %%D in ("%APP%\*") do rmdir /s /q "%%D"
for %%F in ("%APP%\*") do if /i not "%%~xF"==".json" del /f /q "%%F"
robocopy "%OLD%" "%APP%" /E /R:1 /W:1 /NFL /NDL /NJH /NJS >nul
if exist "%REC%version" copy /y "%REC%version" "%APP%\update-rolled-back.flag" >nul
rem Servis kaydi yoksa (yarim kalmis) yeniden yapilir, varsa eski programi gosterecek sekilde guncellenir
sc query superbackup-service >nul 2>&1
if errorlevel 1 (
  sc create superbackup-service binPath= "\"%APP%\superbackup-service.exe\"" start= auto obj= LocalSystem DisplayName= "SuperBackup Service" >nul
) else (
  sc config superbackup-service binPath= "\"%APP%\superbackup-service.exe\"" start= auto >nul
)
sc failure superbackup-service reset= 86400 actions= restart/60000/restart/60000/restart/60000 >nul
del /f /q "%REC%installing"
net start superbackup-service >nul 2>&1
exit /b 0
