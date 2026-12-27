# WindowLink

WindowLink 在 Windows 上共享选定窗口或整块显示器。Android App 可以在同一会话中搜索和切换窗口、输入文字、发送消息，并访问本次授权的文件目录和文本剪贴板。Windows 的 Android 控制页通过 scrcpy 和已授权 ADB 投屏及操作手机。

## 开始使用

0.6.0 预览版：Windows 推荐下载 **Windows-Full-x64.zip**，解压整个目录后运行 `WindowLink.exe`；保留同目录的 `_internal`。Rust 界面与常驻共享后台使用同一个入口，关闭窗口收起到托盘，重复打开可唤起。完整包内置 Python，不需另装。纯 Rust 包不含此后台，仅支持下述独立版功能。FFmpeg、Tailscale 和 Android 工具按需外装。

0.5.3 兼容入口及源码版：桌面端使用 Tailscale，先在被控电脑选择对端和要共享的窗口，开始共享并复制邀请链接。控制端点「连接电脑」或在 Android 粘贴邀请。邀请仅发给授权设备。

- Windows x64：安装 Python 3.11（含 py 启动器），解压后首次运行 Setup.cmd，之后双击 Window Link.cmd。另装具备 gfxcapture 的 FFmpeg 可启用 AVC，未安装时使用 JPEG。
- Ubuntu 22.04 X11：安装 python3-venv、python3-gi、gir1.2-gtk-3.0，解压到 ~/.local/share/windowlink，运行 sh run-linux.sh，可将 WindowLink.desktop 放入 ~/.local/share/applications。只支持选定 X11 窗口、JPEG 和应用接受的鼠标事件，非 Wayland 或全桌面控制。调整目标窗口大小需重新分享。
- Android 9+：安装测试签名 APK，自动画质，顶部和工具栏可独立收放。Android 目前是控制端，手机反控依赖外部授权工具。
- 浏览器需直连 Tailscale 地址；代理改变源地址时主机会拒绝。不要把邀请链接、配对文件或私钥上传到仓库。

1. 在 Windows 打开 [Window Link.cmd](Window%20Link.cmd)。在「选择桌面或窗口」里勾选需要共享的内容，按需勾选「允许操作」「共享文本剪贴板」或选择共享目录。
2. 使用 Tailscale 时选择目标设备并开始共享。同一局域网也可勾选「局域网直连（Android）」并填写电脑与手机的局域网 IPv4。
3. 把邀请链接粘贴到 Android App，或通过面板的「手机 App 打开」发送给已授权 ADB 的手机。Tailscale 邀请还可以用浏览器打开。
4. 手机上点选窗口。顶部标签切换窗口，「更多」提供画质、文件、剪贴板和消息。电脑端结束共享后，本次邀请失效。

使用 Tailscale 配对的设备可以重新连接电脑新开启的授权会话。局域网邀请包含本次 TLS 证书指纹，结束共享后需要新的邀请。

勾选「完整桌面 + 应用窗口」可一次授权显示器和动态窗口列表。用左上角的「窗口列表」查看和搜索全部可用目标。其他 Windows 虚拟桌面上的可捕获窗口会显示桌面名称。选中后确认，电脑会切换到该虚拟桌面。访问最小化的窗口时，可在电脑端启用「最小化后恢复到后台」。

Android 可保存多台 Tailscale 配对设备，在首页逐台连接、重命名或忘记。共享期限默认是「直到手动结束」，也可选限时共享。

关闭 Windows 面板会收起到系统托盘。托盘图标提供「打开 WindowLink」「结束共享」和「退出 WindowLink」。收起面板期间，已授权的活动共享继续运行。

需要指定一台可信手机在 Windows 登录后自动连接时，可在该 Windows 用户的交互会话中运行 `panel.pyw --share-with <电脑 Tailscale IPv4> <手机 Tailscale IPv4>`。这会对指定设备开启不限时的整桌面和窗口控制，并允许配对重连。

## 0.6 开发版

Windows 可直接运行 Rust 的 `windowlink.exe`，旁边放 `windowlink-capture.exe`，无需 Python。它提供应用窗口 JPEG 共享与控制、浏览器接收入口，以及手机投屏（另装 adb 和 scrcpy）。完整桌面、AVC、文件和配对管理仍由 Python 服务提供，使用 `WindowLink Dev.cmd` 启动。启动开发版不会重启既有正式会话；相同地址端口同时只能有一个共享。开发版是本机验证包，不是已发布版本。

Android 开发版首页可发起远程连接或接受已授权 ADB 电脑的协助。每次在手机上开启等待并确认，拒绝或超时不启动。关闭协助只撤销本次 WindowLink 投屏，不撤销系统 ADB 授权。Android 不是独立的公网被控主机。

## 连接模式

1. Tailscale（默认，保留）：选择在线受邀设备，允许原有网络连接。已配对设备管理在完整服务中。
2. 局域网直连：本机与手机填写私网 IPv4，手机使用带 TLS 证书指纹的邀请。
3. 独立穿透：配置受信的 [信令和 TURN](deploy/README.md)，在主机进程注入 `WINDOWLINK_SIGNAL_URL=wss://signal.example.org` 和服务端的 `WINDOWLINK_SIGNAL_KEY`，不带路径。没有内置公网中继。浏览器与 Android 通过 `wlrtc:` 邀请加入。Rust 独立主机需保留本机 WebRTC 转接页，关闭即终止；兼容主机使用 aiortc。独立模式使用一次性会话范围的邀请，持有者可连接直至共享结束；仅发给受信对端。此模式不复用 Tailscale 持久配对，不开放文件接口。

ICE 自动选路，可选强制 TURN（Python 兼容服务需 3.11 及以上）。网络变化后重新协商，切换三种授权模式要结束共享并重新发邀请。已有本机连通性实测，不等于已验证运营商 NAT、公网或真实跨网切换。详见 [验证记录](VALIDATION.md)。

## 构建

Windows 主机需要 Python 3.11、Rust MSVC 和 Node.js。H.264 需要带所需采集过滤器和编码器的 FFmpeg，可用 `WINDOWLINK_FFMPEG` 指定可执行文件。Tailscale 用于其网络模式，反向控制还需 PATH 上的 scrcpy 和 adb。

```powershell
python -m venv target/venv
target/venv/Scripts/python.exe -m pip install -r requirements.txt
npm ci --ignore-scripts
cargo build --release --locked
node desktop_icons.cjs
cargo build --manifest-path console/Cargo.toml --target-dir target/console --release --locked
```

Android 构建使用 JDK 17、Android SDK 36 和 Build Tools 36.0.0。

```powershell
./android/build.ps1 -Sdk $env:ANDROID_HOME
```

输出在 `target/WindowLink-debug.apk`。本项目仍为预览版，外出前请保留备用远程访问方式。
