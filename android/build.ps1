param([string]$Sdk=$env:ANDROID_HOME)
$ErrorActionPreference="Stop"
Set-Location (Split-Path $PSScriptRoot)
$android=Join-Path $Sdk 'platforms/android-36/android.jar'
$tools=Join-Path $Sdk 'build-tools/36.0.0'
if (!(Test-Path $android)) {throw "Android SDK 36 required"}
function RunTool($tool) {
    & $tool @args
    if ($LASTEXITCODE -ne 0) {throw "$tool failed"}
}
$deps=@{
    'com/squareup/okhttp3/okhttp/4.12.0/okhttp-4.12.0.jar'='B1050081B14BB7A3A7E55A4D3EF01B5DCFABC453B4573A4FC019767191D5F4E0'
    'com/squareup/okio/okio-jvm/3.6.0/okio-jvm-3.6.0.jar'='67543F0736FC422AE927ED0E504B98BC5E269FDA0D3500579337CB713DA28412'
    'org/jetbrains/kotlin/kotlin-stdlib/1.9.25/kotlin-stdlib-1.9.25.jar'='F9CDCDBFF1F5DE85380AE526977E683726C2AA42DB1ED6E6E50AE89E496E95FD'
    'org/jetbrains/annotations/13.0/annotations-13.0.jar'='ACE2A10DC8E2D5FD34925ECAC03E4988B2C0F851650C94B8CEF49BA1BD111478'
}
New-Item -ItemType Directory -Force target/libs | Out-Null
$jars=@()
foreach($dep in $deps.Keys) {
    $jar=Join-Path 'target/libs' (Split-Path $dep -Leaf)
    if (!(Test-Path $jar)) {
        RunTool curl.exe -fsSL --max-time 90 "https://repo.maven.apache.org/maven2/$dep" -o $jar
    }
    if ((Get-FileHash $jar).Hash -ne $deps[$dep]) {throw "Wrong dependency digest: $dep"}
    $jars+=$jar
}
$out="target/android-"+[guid]::NewGuid().ToString("N")
New-Item -ItemType Directory -Force "$out/res/drawable","$out/classes","$out/dex","$out/assets/rtc" | Out-Null
foreach($asset in 'index.html','app.css','manager.css','rtc.js','app.js','manager.js') {
    Copy-Item -LiteralPath $asset -Destination "$out/assets/rtc/$asset"
}
Copy-Item -LiteralPath 'node_modules/lucide/dist/umd/lucide.min.js' -Destination "$out/assets/rtc/icons.js"
RunTool node android/icons.cjs "$out/res/drawable"
RunTool "$tools/aapt2.exe" compile --dir "$out/res" -o "$out/res.zip"
RunTool "$tools/aapt2.exe" link -I $android -A "$out/assets" --manifest android/AndroidManifest.xml --java "$out/src" -o "$out/base.apk" "$out/res.zip"
$src=Get-ChildItem android/src,"$out/src" -Filter *.java -Recurse | ForEach-Object FullName
RunTool javac -encoding UTF-8 --release 11 -classpath (($jars+@($android))-join ';') -d "$out/classes" @src
RunTool jar cf "$out/main.jar" -C "$out/classes" .
RunTool "$tools/d8.bat" --lib $android --min-api 28 --output "$out/dex" "$out/main.jar" @jars
RunTool jar uf "$out/base.apk" -C "$out/dex" .
RunTool "$tools/zipalign.exe" -f 4 "$out/base.apk" "$out/aligned.apk"
$key="$env:USERPROFILE/.android/debug.keystore"
if (!(Test-Path $key)) {
    New-Item -ItemType Directory -Force "$env:USERPROFILE/.android" | Out-Null
    RunTool keytool -genkeypair -keystore $key -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 -storepass android -keypass android -dname 'CN=Android Debug,O=Android,C=US'
}
RunTool "$tools/apksigner.bat" sign --ks $key --ks-key-alias androiddebugkey --ks-pass pass:android --out target/WindowLink-debug.apk "$out/aligned.apk"
RunTool "$tools/apksigner.bat" verify target/WindowLink-debug.apk
Get-Item target/WindowLink-debug.apk | Select-Object FullName,Length
