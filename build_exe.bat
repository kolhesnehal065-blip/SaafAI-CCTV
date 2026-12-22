@echo off
cd /d "%~dp0"
echo Installing PyInstaller and agent dependencies...
pip install pyinstaller requests opencv-python-headless python-dotenv --quiet
echo Building SaafAI-Agent.exe...
python -m PyInstaller --noconfirm --onefile --windowed --name SaafAI-Agent agent_gui.py
echo.
echo Build complete! Share: dist\SaafAI-Agent.exe
pause

