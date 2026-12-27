param([string]$Python="target/pkgvenv/Scripts/python.exe")
$ErrorActionPreference="Stop"
Set-Location $PSScriptRoot
function RunTool($tool) {
    & $tool @args
    if ($LASTEXITCODE) {throw "$tool failed"}
}
$previous=$env:RUSTFLAGS
try {
    $env:RUSTFLAGS="--remap-path-prefix=$PSScriptRoot=. --remap-path-prefix=$env:USERPROFILE=/build"
    RunTool cargo build --manifest-path console/Cargo.toml --target-dir target/public-ui --locked -j 5
    RunTool cargo build --release --target-dir target/publicbuild --locked
} finally {
    $env:RUSTFLAGS=$previous
}
RunTool $Python -m PyInstaller --noconfirm --onedir --windowed --name WindowLink --noupx --log-level WARN --distpath target/dist --specpath target --workpath target/pkg-build --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 --hidden-import pystray._win32 --hidden-import cryptography --hidden-import pyvda --hidden-import PIL.ImageTk panel.pyw
$root="target/dist/WindowLink/_internal"
foreach($path in "node_modules/lucide/dist/umd","target/console/release","target/release"){
    New-Item -Type Directory -Force -Path "$root/$path" | Out-Null
}
Copy-Item -LiteralPath index.html,app.css,app.js,manager.css,manager.js,rtc.js -Destination $root
Copy-Item -LiteralPath "node_modules/lucide/dist/umd/lucide.min.js" -Destination "$root/node_modules/lucide/dist/umd"
Copy-Item -LiteralPath "node_modules/lucide/LICENSE" -Destination "$root/node_modules/lucide"
Copy-Item -LiteralPath "target/public-ui/debug/windowlink.exe" -Destination "$root/target/console/release"
Copy-Item -LiteralPath "target/publicbuild/release/windowlink-capture.exe" -Destination "$root/target/release"
