@echo off
rem Linux servisini derler (Windows'ta, Docker Desktop ile): linux-service\build\superbackup-linux.tar.gz
rem Derleme eski bir Linux'un (manylinux2014) icinde yapilir: program yeni Linux'larin hepsinde calisir.
rem Gereken: Docker Desktop acik olmali. Ilk seferde birkac dakika surer.
cd /d "%~dp0"
docker run --rm -v "%~dp0.:/src" -w /src quay.io/pypa/manylinux2014_x86_64 bash build/build.sh || goto :error
echo.
echo Hazir: %~dp0build\superbackup-linux.tar.gz
echo Sunucuda /opt/backup-project/downloads/ klasorune bu adla koy.
pause
exit /b 0

:error
echo.
echo HATA: yukaridaki mesaja bak. Docker Desktop acik mi?
pause
exit /b 1