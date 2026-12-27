//! The browser owns WebRTC. The Rust process keeps signalling credentials and
//! the private capture endpoint out of both the invitation and the browser.
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    env,
    io::{self, Read, Write},
    net::{TcpListener, TcpStream},
    sync::mpsc::{self, Receiver, Sender},
    thread,
    time::{Duration, Instant},
};
use tungstenite::{client::IntoClientRequest, stream::MaybeTlsStream, Message, WebSocket};

type Result<T> = std::result::Result<T, String>;
type Socket = WebSocket<MaybeTlsStream<TcpStream>>;

#[test]
#[ignore = "requires check_rust_ice.py's isolated window and local signalling"]
fn fixture_session() {
    let name = env::var("WL_FIXTURE_TITLE").unwrap();
    assert!(name.starts_with("WindowLink test "));
    let window = crate::capture::windows()
        .unwrap()
        .into_iter()
        .find(|w| w.2 == name)
        .unwrap();
    let (tx, rx) = mpsc::channel();
    let (out, events) = mpsc::channel();
    let task = thread::spawn(move || {
        serve(
            vec![window],
            false,
            false,
            1,
            env::var_os("WL_FIXTURE_RELAY").is_some(),
            rx,
            out,
        )
    });
    let mut copied = false;
    while let Ok(data) = events.recv_timeout(Duration::from_secs(35)) {
        if data["test_page"].is_string() || data["clipboard"].is_string() {
            // Test-only values consumed through an anonymous child pipe.
            println!("WL_PIPE:{data}");
        }
        if !copied && data["state"]["ready"] == true {
            tx.send(json!({"op":"copy"})).unwrap();
            copied = true;
        }
        if let Some(path @ ("direct" | "relay")) = data["state"]["route"].as_str() {
            println!("WL_PATH:{path}");
        }
    }
    drop(tx);
    let result = task.join().unwrap();
    assert!(copied, "bridge never ready: {result:?}");
}
fn send<T: Read + Write>(ws: &mut WebSocket<T>, msg: Value) -> Result<()> {
    ws.send(Message::text(msg.to_string()))
        .map_err(|_| "连接已结束".into())
}
fn read<T: Read + Write>(ws: &mut WebSocket<T>) -> Result<Option<Message>> {
    match ws.read() {
        Ok(Message::Close(_)) => Err("连接已关闭".into()),
        Ok(m) => Ok(Some(m)),
        Err(tungstenite::Error::Io(e))
            if matches!(
                e.kind(),
                io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
            ) =>
        {
            Ok(None)
        }
        Err(_) => Err("传输中断".into()),
    }
}
fn tune(sock: &TcpStream) -> Result<()> {
    sock.set_nodelay(true)
        .and_then(|_| sock.set_write_timeout(Some(Duration::from_secs(3))))
        .and_then(|_| sock.set_read_timeout(Some(Duration::from_millis(3))))
        .map_err(|_| "无法初始化连接".into())
}
fn open(addr: &str, origin: Option<&str>) -> Result<Socket> {
    let mut request = addr.into_client_request().map_err(|_| "地址无效")?;
    if let Some(origin) = origin {
        request
            .headers_mut()
            .insert("Origin", origin.parse().map_err(|_| "地址无效")?);
    }
    let (ws, _) =
        tungstenite::client::connect_with_config(request, None, 0).map_err(|_| "无法连接服务")?;
    match ws.get_ref() {
        MaybeTlsStream::Plain(sock) => tune(sock)?,
        MaybeTlsStream::NativeTls(tls) => tune(tls.get_ref())?,
        _ => return Err("不支持的连接".into()),
    }
    Ok(ws)
}

fn page(listener: &TcpListener, ticket: &str) -> Result<Option<WebSocket<TcpStream>>> {
    let Ok((mut tcp, _)) = listener.accept() else {
        return Ok(None);
    };
    tcp.set_nonblocking(false).map_err(|_| "不能读取本机请求")?;
    let host = listener.local_addr().unwrap().to_string();
    let _ = tcp.set_read_timeout(Some(Duration::from_secs(2)));
    let _ = tcp.set_write_timeout(Some(Duration::from_secs(2)));
    let mut peek = [0; 8192];
    let deadline = Instant::now() + Duration::from_secs(2);
    let n = loop {
        let n = tcp.peek(&mut peek).unwrap_or_default();
        if n == 0 || Instant::now() > deadline {
            return Ok(None);
        }
        if peek[..n].windows(4).any(|s| s == b"\r\n\r\n") {
            break n;
        }
        thread::sleep(Duration::from_millis(3));
    };
    let raw = String::from_utf8_lossy(&peek[..n]);
    if !raw
        .lines()
        .any(|l| l.eq_ignore_ascii_case(&format!("Host: {host}")))
    {
        return Ok(None);
    }
    if raw.starts_with("GET /bridge ") {
        if !raw
            .lines()
            .any(|l| l.eq_ignore_ascii_case(&format!("Origin: http://{host}")))
        {
            return Ok(None);
        }
        let Ok(mut ws) = tungstenite::accept(tcp) else {
            return Ok(None);
        };
        if matches!(ws.read(),Ok(Message::Text(t)) if t.as_str()==ticket) {
            tune(ws.get_ref())?;
            return Ok(Some(ws));
        }
        return Ok(None);
    }
    let (mime, body) = if raw.starts_with("GET / ") {
        ("text/html","<!doctype html><html lang=zh><meta charset=utf-8><title>WindowLink</title><script defer src='/rtc_sender.js'></script><body></body></html>")
    } else if raw.starts_with("GET /rtc_sender.js ") {
        ("text/javascript", include_str!("rtc_sender.js"))
    } else {
        return Ok(None);
    };
    let mut discard = [0; 8192];
    let _ = tcp.read(&mut discard);
    let _=write!(tcp,"HTTP/1.1 200 OK\r\nContent-Type: {mime}; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src ws://{host}; frame-ancestors 'none'\r\n\r\n{body}",body.len());
    Ok(None)
}

pub fn serve(
    targets: Vec<(i64, u32, String)>,
    control: bool,
    restore: bool,
    minutes: u64,
    relay: bool,
    rx: Receiver<Value>,
    ui: Sender<Value>,
) -> Result<()> {
    let url = env::var("WINDOWLINK_SIGNAL_URL")
        .unwrap_or_default()
        .trim_end_matches('/')
        .to_owned();
    let parsed = url::Url::parse(&url).map_err(|_| "信令地址无效")?;
    if !(parsed.scheme() == "wss"
        || parsed.scheme() == "ws" && parsed.host_str() == Some("127.0.0.1"))
        || parsed.path() != "/"
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {
        return Err("请使用 wss:// 信令地址".into());
    }
    let key = env::var("WINDOWLINK_SIGNAL_KEY").unwrap_or_default();
    if key.len() < 32 {
        return Err("未配置信令凭据".into());
    }
    let room = format!("{:032x}", rand::random::<u128>());
    let token = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 24]>());
    let invite = format!(
        "wlrtc:{}",
        URL_SAFE_NO_PAD
            .encode(json!({"url":url,"room":room,"token":token,"relay":relay}).to_string())
    );
    let auth = format!("{:x}", Sha256::digest(format!("windowlink:{token}")));
    let mut signal = open(&format!("{url}/v1/{room}/host"), None)?;
    send(&mut signal, json!({"auth":auth,"server":key}))?;
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|_| "本机转接不可用")?;
    listener.set_nonblocking(true).map_err(|_| "无法启动转接")?;
    let ticket = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 24]>());
    let browser_url = format!("http://{}/#{ticket}", listener.local_addr().unwrap());
    let (cmd, requests) = mpsc::channel();
    let (updates, events) = mpsc::channel();
    thread::spawn(move || {
        if let Err(e) = crate::native_host::serve_loopback(
            targets,
            control,
            restore,
            minutes,
            requests,
            updates.clone(),
        ) {
            let _ = updates.send(json!({"error":e}));
        }
    });
    let first = events
        .recv_timeout(Duration::from_secs(15))
        .map_err(|_| "窗口启动超时")?;
    let local = first["clipboard"]
        .as_str()
        .ok_or_else(|| first["error"].as_str().unwrap_or("无法绑定窗口").to_owned())?;
    let (origin, local_token) = local.split_once("/#").ok_or("本机地址无效")?;
    let started = Instant::now();
    let mut state = json!({"active":true,"note":"等待本机 WebRTC 窗口","control":control,"route":"","peer":"WebRTC"});
    let _ = ui.send(json!({"state":state}));
    #[cfg(test)]
    let _ = ui.send(json!({"test_page":browser_url}));
    #[cfg(not(test))]
    webbrowser::open(&browser_url).map_err(|_| "无法打开本机 WebRTC 页面")?;
    let mut page = loop {
        if started.elapsed() > Duration::from_secs(45) {
            return Err("本机浏览器启动超时".into());
        }
        match rx.try_recv() {
            Ok(m) if m["op"] == "stop" => return Ok(()),
            Err(mpsc::TryRecvError::Disconnected) => return Ok(()),
            _ => {}
        }
        if let Some(ws) = page(&listener, &ticket)? {
            break ws;
        }
        thread::sleep(Duration::from_millis(15));
    };
    drop(listener);
    send(
        &mut page,
        json!({"type":"init","room":room,"token":token,"relay":relay}),
    )?;
    let mut local_ws: Option<Socket> = None;
    let mut awaiting = false;
    let mut ready = false;
    let mut path = String::new();
    let mut last = Value::Null;
    loop {
        match rx.try_recv() {
            Ok(m) if m["op"] == "stop" => return Ok(()),
            Ok(m) if m["op"] == "copy" && ready => {
                let _ = ui.send(json!({"clipboard":invite}));
            }
            Ok(m) if m["op"] == "pause" || m["op"] == "chat" => {
                let _ = cmd.send(m);
            }
            Err(mpsc::TryRecvError::Disconnected) => return Ok(()),
            _ => {}
        }
        match events.try_recv() {
            Ok(m) if m["state"].is_object() => state = m["state"].clone(),
            Err(mpsc::TryRecvError::Disconnected) => return Ok(()),
            _ => {}
        }
        if let Some(Message::Text(t)) = read(&mut signal)? {
            let msg: Value = serde_json::from_str(&t).map_err(|_| "信令无效")?;
            match msg["type"].as_str() {
                Some("ready") => ready = true,
                Some("left" | "joined") => {
                    local_ws = None;
                    awaiting = false;
                    path.clear();
                }
                Some("offer") => {}
                _ => return Err("无效信令".into()),
            }
            send(&mut page, msg)?;
        }
        if let Some(Message::Text(t)) = read(&mut page)? {
            let msg: Value = serde_json::from_str(&t).map_err(|_| "转接数据无效")?;
            match msg["type"].as_str() {
                Some("answer") => send(&mut signal, msg)?,
                Some("open") => awaiting = true,
                Some("close") => {
                    local_ws = None;
                    awaiting = false;
                    path.clear();
                }
                Some("in") if awaiting => {
                    awaiting = false;
                    if msg["data"] != token {
                        return Err("邀请无效".into());
                    }
                    let mut endpoint =
                        open(&format!("ws://{}/session", &origin[7..]), Some(origin))?;
                    endpoint
                        .send(Message::text(local_token.to_owned()))
                        .map_err(|_| "授权失败")?;
                    local_ws = Some(endpoint);
                }
                Some("in") => {
                    if let (Some(ws), Some(data)) = (local_ws.as_mut(), msg["data"].as_str()) {
                        if data.len() > 8192 {
                            return Err("请求过长".into());
                        }
                        let item: Value = serde_json::from_str(data).map_err(|_| "请求无效")?;
                        if item["op"] == "route" {
                            if let Some(route @ ("direct" | "relay")) = item["path"].as_str() {
                                path = route.to_owned();
                            }
                        } else {
                            ws.send(Message::text(data.to_owned()))
                                .map_err(|_| "共享已结束")?;
                        }
                    }
                }
                _ => {}
            }
        }
        if let Some(ws) = &mut local_ws {
            match read(ws)? {
                Some(Message::Text(v)) => send(&mut page, json!({"type":"out","data":v.as_str()}))?,
                Some(m @ Message::Binary(_)) => page.send(m).map_err(|_| "画面转接已结束")?,
                _ => {}
            }
        }
        state["route"] = json!(path);
        state["ready"] = json!(ready);
        state["peer"] = json!("WebRTC");
        if state != last {
            let _ = ui.send(json!({"state":state}));
            last = state.clone();
        }
    }
}
