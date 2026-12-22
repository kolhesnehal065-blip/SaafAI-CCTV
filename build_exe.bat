@echo off
cd /d "%~dp0"
echo Installing build & agent dependencies...
pip install pyinstaller pillow requests opencv-python-headless python-dotenv --quiet

echo Generating Windows icon from saafai-mascot.jpg...
python -c "from PIL import Image; img = Image.open('backend/static/assets/saafai-mascot.jpg').convert('RGBA'); img.save('saafai-icon.ico', sizes=[(256,256),(128,128),(64,64),(32,32),(16,16)])"

echo Building SaafAI-Station-Agent.exe...
python -m PyInstaller --noconfirm --onefile --windowed --icon saafai-icon.ico --add-data "backend/static/assets/saafai-logo.jpg;backend/static/assets" --add-data "backend/static/assets/saafai-mascot.jpg;backend/static/assets" --name SaafAI-Station-Agent SaafAI_Station_Agent.py

echo Building SaafAI-Auto-Service.exe...
python -m PyInstaller --noconfirm --onefile --windowed --icon saafai-icon.ico --add-data "backend/static/assets/saafai-logo.jpg;backend/static/assets" --add-data "backend/static/assets/saafai-mascot.jpg;backend/static/assets" --name SaafAI-Auto-Service SaafAI_Auto_Service.py

echo.
echo Build complete!
echo   1. dist\SaafAI-Station-Agent.exe
echo   2. dist\SaafAI-Auto-Service.exe
pause
