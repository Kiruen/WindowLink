# WindowLink 信令与 TURN

信令与被控主机可以分开运行。对外只提供经过 TLS 终止的 WSS 信令和经过认证的 TURN。信令只在内存中维护房间和端点，不保存 SDP，不转发桌面内容。这里没有默认的公共服务器。

## 信令

服务端使用 Python 3.11 及 `aiohttp>=3.12,<4`。通过服务管理器的受限密钥文件注入环境变量，不要把真实值写进示例、命令历史、日志或版本库。

| 变量 | 说明 |
| --- | --- |
| WINDOWLINK_SIGNAL_KEY | 创建房间的权限，仅部署到信令服务和受信的共享主机。建议使用独立的 32 字节随机数转十六进制。 |
| WINDOWLINK_SIGNAL_PORT | 本机端口，默认 21139。 |
| WINDOWLINK_STUN_URLS | 逗号分隔的 STUN 地址，例如 `stun:turn.example.org:3478`。 |
| WINDOWLINK_TURN_URLS | 逗号分隔，例如 `turn:turn.example.org:3478?transport=udp,turns:turn.example.org:5349?transport=tcp`。具体可用传输取决于客户端。 |
| WINDOWLINK_TURN_SECRET | 启用 TURN 时必填，只在信令和 coturn 之间共享。用另一份独立 32 字节随机数转十六进制；绝不分发给客户端。 |

从项目根目录运行 `python signal_server.py`，只绑定 `127.0.0.1`。使用单进程，不要在多个内存互不相通的 worker 间轮询。前置 HTTPS 服务使用可信证书，保留 WebSocket Upgrade，空闲超时至少 60 秒，按源地址限流，禁用路径和请求体日志。下面是已配置 TLS 的 Nginx server 内的信令路由片段；不要用它公开项目目录。

```nginx
location ^~ /v1/ {
    access_log off;
    proxy_pass http://127.0.0.1:21139;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 90s;
    proxy_buffering off;
}
```

控制端不接收服务器密钥。每个房间只允许一位主机和一个控制端；首包限时 5 秒，认证后只允许带 MAC 的完整 offer/answer，MAC 由端点验证。服务端只检查 MAC 格式，不持有邀请中的端到端签名密钥。默认 24 小时清理房间，主机离线时关闭控制端信令连接，控制端退出时允许新连接。已建立的 WebRTC 通道由共享主机负责撤销，断开信令不等同于撤销权限。

关闭码：4001 主机离线或房间不存在，4003 授权/格式错误，4008 超时或限流，4009 占用或请求冲突。上限 128 个房间，单房间每分钟最多 30 次加入，单连接每分钟最多 30 条协商消息。

## TURN

适用于管理员自行管理的专用 coturn 主机。根据 [coturn 示例](https://github.com/coturn/coturn/blob/master/examples/etc/turnserver.conf) 和 [TURN REST 凭据格式](https://datatracker.ietf.org/doc/html/draft-uberti-behave-turn-rest-00)，使用 `use-auth-secret`。将 [turnserver.conf.example](turnserver.conf.example) 中的域名、证书路径和监听 IP 换成实际值，并通过受限配置文件注入相同的 `static-auth-secret`。示例没有可用密钥。不要启用匿名模式、开放回环转发或复用示例域名。仅允许必要的监听端口和中继端口，生产主机应隔离内网和管理面，并在出站防火墙上限制对非公网地址和本机服务的访问。NAT 后的 coturn 还需要正确的外部 IP 映射。配置 TLS 端口并不保证所有客户端都会尝试 TCP。

信令端只在认证成功后签发 600 秒凭据；主机在控制端每次加入时得到更新凭据。两台服务器应保持时钟同步。已签出的凭据在过期前仍可能用于申请分配，不能将结束共享等同于即时撤回 TURN 凭据。TURN 并发和流量限额需由管理员按实际资源再调整。

## 受控回归

项目根目录执行 `python check_signal.py` 验证认证、独占、SDP 与 MAC 转发、重连、到期和凭据签发。带真实 TURN 的本机回归还需要 Go 和 `aioice`（可使用装有 aiortc 的 Python 环境）：

```powershell
go -C deploy/turn-test build -trimpath -o ../../target/wlturn.exe .
python check_signal.py --turn
python check_signal.py --turn --tcp
```

Linux 构建时去掉文件名的 `.exe`。Pion 测试进程的监听和中继地址均为回环，目标 IP 仅可为本机接口地址，读取随机测试密钥，标准输入关闭或 10 分钟后自动退出。测试要求两端分别完成真实分配并双向传输，不能把仅拿到凭据当成通过。

`--tcp` 将客户端至 TURN 的传输限制为 TCP，服务器仍为对端分配 UDP 中继地址。这不是实际蜂窝网、双层 NAT 或 UDP 受限网络验收。异网验收须在关闭 Tailscale 的两端验证首帧、往返时延、选择的 candidate pair、媒体字节数、切网恢复和撤销。强制中继场景须观察实际选中的 relay 候选；若关闭中继且无直连可用，则应可见失败并且不发生授权降级。
