@echo off
cd /d "%~dp0"
if not exist "target\console\debug\windowlink.exe" if not exist "target\console\release\windowlink.exe" (
    cargo build --locked --manifest-path console\Cargo.toml --target-dir target\console || exit /b 1
)
start "" "%~dp0target\venv\Scripts\pythonw.exe" "%~dp0panel.pyw" --dev-console
