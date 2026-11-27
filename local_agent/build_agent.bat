@echo off
echo Installing PyInstaller...
pip install pyinstaller

echo Building CCTV-Agent executable...
pyinstaller --noconfirm CCTV-Agent.spec

echo Copying required assets to dist folder...
copy ffmpeg.exe dist\
copy .env dist\

echo.
echo Build Complete!
echo You can find the standalone application in the 'dist' folder.
echo To deploy to a new laptop, simply copy the 'dist' folder!
