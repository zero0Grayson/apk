@echo off
chcp 65001 >nul
echo ==========================================
echo   APK 自动工坊 - Windows 单文件 EXE 打包
echo ==========================================
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller
python -m unittest discover -s tests -v
if errorlevel 1 (
    echo 单元测试未通过，已停止打包。
    pause
    exit /b 1
)
pyinstaller --noconfirm --clean APKAutoBuilder.spec
if exist "dist\APKAutoBuilder.exe" (
    echo.
    echo 打包成功！单文件程序位于：dist\APKAutoBuilder.exe
) else (
    echo 打包失败，请检查上方输出信息。
)
pause
