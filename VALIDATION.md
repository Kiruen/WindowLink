# WindowLink 0.6 开发版验证

2026-12-27。本地开发构建，未替换已发布的 0.5.3。未将地址、录屏、邀请或真实会话内容写入本文。

## 运行边界

| 入口 | 主机能力 | 依赖与限制 |
| --- | --- | --- |
| Windows 独立程序 | Rust 窗口采集、JPEG、定向输入；Tailscale / 局域网 TLS / 独立 ICE；连接其他电脑、手机协助 | 两个 EXE。仅系统 PATH 启动通过，无 Python 模块。独立穿透时保留本地浏览器转接页；手机协助另需已授权 ADB 和 scrcpy |
| Windows 完整服务 | 同一 Rust UI，整桌面、AVC、托盘、配对、文件和剪贴板 | Python 服务。独立穿透使用 aiortc + JPEG；文件与持久配对仅限原有支持的链路 |
| Ubuntu X11 | 同一 Rust UI 加 Python 服务；定向窗口 JPEG、鼠标、可映射键盘 | 非 Wayland；新 X11 键盘事件有单测，未在真实应用验收。原有 Ubuntu 安装未更新 |
| Android | 原生 AVC/JPEG 控制端；独立邀请使用 APK 内置 WebView 页面；可接受已授权 ADB 电脑的单次协助 | 测试签名；真机拒绝路径通过。非免 ADB 手机主机，未证明 Android 到 Android 互控 |

## 文字闪烁

症状分为编码后静止字边变化、网络停顿及切档重启，不共用一个指标。基线整桌面已优先软编，但应用页签仍优先硬编。均衡档改用相同的固定 QP、关闭场景触发的额外关键帧。Android 在一次解码积压中只提交最新可用帧，复用画面变换，暂停时不接受迟到 JPEG，恢复后重新拉帧。原始输入丢弃预测链后强制喂帧至下一个关键帧，避免静止时只按 5 fps 等待。低流量档继续限制码率，不能将下列数据外推到所有档位。

测试方式：`check_soak.py --single --legacy --seconds 36 --log target/comparison.jsonl`。Windows FFmpeg、Pillow、NumPy、Consolas，1280×720、30 fps，1,080 帧。左侧固定文字，右侧滚动、跳转及暂停。解码后取 512×200 静止区，按相邻帧 Y 平面绝对差均值统计，阈值大于 1。原始输入和解码结果仅用于合成负载。

| 方案 | 超阈值次数 / 1,079 | 峰值 | 静止区相对原图 MAE | Mbps |
| --- | ---: | ---: | ---: | ---: |
| 旧单窗口 AMF 配置 | 954 | 14.593 | 11.394 | 2.523 |
| 旧桌面均衡 | 5 | 1.036 | 3.065 | 6.574 |
| 新均衡 QP 30 | 0 | 0.003 | 3.187 | 5.736 |

静止区稳定性明显改善，单窗口比旧 AMF 多耗带宽，较旧桌面平均重建误差略增。固定 QP 不提供带宽上限；不代表用户手机上的全部闪烁已消失。限制到约 2.5 Mbps 的长 GOP、CRF 和渐进刷新候选均仍有超阈值帧。

对照实现：[Sunshine](https://github.com/LizardByte/Sunshine/blob/master/src/video.cpp) 在支持按需关键帧时采用长 GOP；[RustDesk](https://github.com/rustdesk/rustdesk/blob/master/src/server/video_service.rs) 区分录制和交互式会话；[Moonlight Android](https://github.com/moonlight-stream/moonlight-android/blob/master/app/src/main/java/com/limelight/binding/video/MediaCodecDecoderRenderer.java) 限制输出排队。本项目 FFmpeg 命令行没有按需 IDR 通路，因此仍保留周期性关键帧，并用本机实测选参。这不是与竞品同负载跑分。

## Android 真机连续测试

独立 TLS 局域网会话，受控合成 raw 输入，无真实桌面。每轮在约 1/3 处关闭视频通道、约 2/3 处停服 50 秒。记录主机队列、编码输出、ACK、手机纹理呈现与 RTT，第三轮增加事件循环及网络探针。不是 WGC、DXGI、长达 24 小时的无人值守或真实蜂窝实测。

| 运行 | 秒 | 主机发送帧 | 主机队列丢弃 | 视频流数 | 各段呈现间隔 p95 的中位数 | 停服期间完整间隔 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 旧桌面配置 | 420 | 8,105 | 6 | 5 | 82 ms | 51.869 s |
| 新配置，网络及主机负载波动 | 420 | 6,577 | 817 | 14 | 75 ms | 51.776 s |
| 新单窗配置，带探针 | 600 | 12,196 | 0 | 5 | 74 ms | 51.810 s |

合计 26,878 帧、581 份手机呈现统计。第二轮存在明显退化，不能根据区间中位数断言弱网稳定性提高。第三轮 550 次 ICMP 命令有 9 次未识别成功，6 个采样区间的事件循环最大延迟超过 200 ms；一次 827 ms 画面间隔伴随 747 ms 事件循环延迟。零主机丢帧时亦记录到 4.855 s 计划外呈现间隔；这些是相关性，非单一因果结论。850 ms 接收端阻塞回环测试中丢弃 13 个积压帧，控制 ping 可用，剩余 50 帧可完整解码。

## 网络验证

真实 Edge 与主机、本机 Pion TURN 测试工具、临时信令，未使用公网凭据。统计为单次启动到首次采样，不能用来比较公网速度。

| 用例 | 首次采样 | 结果 |
| --- | ---: | --- |
| Rust 原生窗口到 Edge，ICE 直连 | 1.266 s | 显示 direct，转接页关闭后停止 |
| Rust 原生窗口到 Edge，强制 TURN | 1.625 s | 显示 relay，转接页关闭后停止 |
| aiortc 到 Edge，ICE 直连 | 2.391 s | 只读、暂停、重连、撤销通过 |
| aiortc 到 Edge，TURN / UDP | 1.703 s | 同上 |
| aiortc 到 Edge，TURN / TCP | 2.390 s | 同上，TCP 指到 TURN 的接入段 |
| 自动 ICE，接收端策略仅允许中继 | 1.375 s | 自动选择 relay，重连通过 |

信令认证、单房间独占、短期中继凭据、错误签名和中继不可用时拒绝强制模式均有本机测试。测试不涉及更改系统路由或停用正式 Tailscale。未部署公网 WSS、STUN 或 TURN，未验收真实蜂窝异网、双层 NAT、物理切网、持续中继流量或跨设备成功率。运行步骤见 [部署文档](deploy/README.md)。

回归入口：`cargo test --locked --manifest-path console/Cargo.toml --target-dir target/console`，随后执行 `check_rust_ice.py`（可加 `--turn`），`check_ice.py`（可加 `--turn`、`--turn --tcp` 或 `--turn --viewer-relay`），`check_signal.py`，`android/check_viewer.py`。浏览器测试使用 Playwright 与 Edge；TURN 测试需先构建本地 Pion 测试工具。测试脚本不属于正式安装包。
