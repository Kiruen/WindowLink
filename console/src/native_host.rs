//! Single-peer JPEG server. The capture and input objects never leave the sharing worker.
use crate::capture::Capture;
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use rustls::{ServerConfig, ServerConnection, StreamOwned};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    io::{self, Cursor, Read, Write},
    net::{Ipv4Addr, TcpListener, TcpStream},
    sync::{
        mpsc::{self, Receiver, Sender, TryRecvError},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use tungstenite::{
    protocol::{frame::coding::CloseCode, CloseFrame, WebSocketConfig},
    Message, WebSocket,
};

fn allowed(ip: Ipv4Addr, lan: bool) -> bool {
    if lan {
        ip.is_private()
    } else {
        let [a, b, ..] = ip.octets();
        a == 100 && (64..=127).contains(&b)
    }
}

fn tls(local: &str) -> Result<(Arc<ServerConfig>, String), String> {
    let generated =
        rcgen::generate_simple_self_signed(vec![local.to_owned()]).map_err(|_| "证书生成失败")?;
    let der = generated.cert.der().clone();
    let pin = format!(".{:x}", Sha256::digest(der.as_ref()));
    let key = rustls::pki_types::PrivatePkcs8KeyDer::from(generated.key_pair.serialize_der());
    let cfg =
        ServerConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
            .with_safe_default_protocol_versions()
            .map_err(|_| "TLS 版本不可用")?
            .with_no_client_auth()
            .with_single_cert(vec![der], key.into())
            .map_err(|_| "TLS 证书不可用")?;
    Ok((Arc::new(cfg), pin))
}

fn asset(path: &str) -> Option<(&'static str, &'static [u8])> {
    Some(match path {
        "/" => ("text/html", include_bytes!("../../index.html")),
        "/app.js" => ("text/javascript", include_bytes!("../../app.js")),
        "/manager.js" => ("text/javascript", include_bytes!("../../manager.js")),
        "/rtc.js" => ("text/javascript", include_bytes!("../../rtc.js")),
        "/icons.js" => (
            "text/javascript",
            include_bytes!("../../node_modules/lucide/dist/umd/lucide.min.js"),
        ),
        "/app.css" => ("text/css", include_bytes!("../../app.css")),
        "/manager.css" => ("text/css", include_bytes!("../../manager.css")),
        _ => return None,
    })
}

trait Transport: Read + Write + Send {}
impl<T: Read + Write + Send> Transport for T {}
// Replay the inspected HTTP bytes into tungstenite so it performs its own handshake validation.
struct Wire {
    head: Cursor<Vec<u8>>,
    inner: Box<dyn Transport>,
    deadline: Option<Instant>,
}
impl Read for Wire {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if self.deadline.is_some_and(|t| Instant::now() >= t) {
            return Err(io::ErrorKind::TimedOut.into());
        }
        let n = self.head.read(out)?;
        if n != 0 {
            Ok(n)
        } else {
            self.inner.read(out)
        }
    }
}
impl Write for Wire {
    fn write(&mut self, x: &[u8]) -> io::Result<usize> {
        self.inner.write(x)
    }
    fn flush(&mut self) -> io::Result<()> {
        self.inner.flush()
    }
}
type Client = WebSocket<Wire>;

struct Access {
    host: String,
    origin: String,
    token: String,
    config: Option<Arc<ServerConfig>>,
}
fn authorized(hello: &str, token: &str) -> bool {
    let plain = hello
        .strip_prefix("app-avc:")
        .or_else(|| hello.strip_prefix("app:"))
        .unwrap_or(hello);
    bool::from(token.as_bytes().ct_eq(plain.as_bytes()))
}
fn close(ws: &mut Client, code: u16) {
    let _ = ws.close(Some(CloseFrame {
        code: CloseCode::Library(code),
        reason: "".into(),
    }));
}

fn accept(stream: TcpStream, access: &Access) -> Option<Client> {
    stream.set_nonblocking(false).ok()?;
    stream.set_nodelay(true).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(3))).ok()?;
    stream
        .set_write_timeout(Some(Duration::from_secs(2)))
        .ok()?;
    let handle = stream.try_clone().ok()?;
    let inner: Box<dyn Transport> = if let Some(tls) = &access.config {
        Box::new(StreamOwned::new(
            ServerConnection::new(tls.clone()).ok()?,
            stream,
        ))
    } else {
        Box::new(stream)
    };
    let mut wire = Wire {
        head: Cursor::new(Vec::new()),
        inner,
        deadline: Some(Instant::now() + Duration::from_secs(6)),
    };
    let mut bytes = [0; 16384];
    let mut len = 0;
    let mut headers = [httparse::EMPTY_HEADER; 64];
    while !bytes[..len].windows(4).any(|x| x == b"\r\n\r\n") {
        let n = wire.read(&mut bytes[len..]).ok()?;
        if n == 0 {
            return None;
        }
        len += n;
    }
    let mut req = httparse::Request::new(&mut headers);
    if !req.parse(&bytes[..len]).ok()?.is_complete() || req.method != Some("GET") {
        return None;
    }
    let matches = |key: &str, value: &str, required: bool| {
        let mut fields = req
            .headers
            .iter()
            .filter(|h| h.name.eq_ignore_ascii_case(key));
        fields
            .next()
            .map_or(!required, |field| field.value == value.as_bytes())
            && fields.next().is_none()
    };
    let path = req.path?;
    if !matches("Host", &access.host, true)
        || !matches("Origin", &access.origin, path == "/session")
    {
        return None;
    }
    if path != "/session" {
        let (mime, data) = asset(path)?;
        let scheme = if access.config.is_some() { "wss" } else { "ws" };
        write!(wire,"HTTP/1.1 200 OK\r\nContent-Type: {mime}; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: default-src 'self'; connect-src {scheme}://{}; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'\r\nConnection: close\r\n\r\n",data.len(),access.host).ok()?;
        wire.write_all(data).ok()?;
        wire.flush().ok()?;
        return None;
    }
    wire.head = Cursor::new(bytes[..len].to_vec());
    let cfg = WebSocketConfig::default()
        .max_message_size(Some(8192))
        .max_frame_size(Some(8192));
    let mut ws = tungstenite::accept_with_config(wire, Some(cfg)).ok()?;
    if !matches!(ws.read(),Ok(Message::Text(ref t)) if authorized(t.as_str(),&access.token)) {
        close(&mut ws, 4003);
        return None;
    }
    ws.get_mut().deadline = None;
    handle
        .set_read_timeout(Some(Duration::from_millis(25)))
        .ok()?;
    Some(ws)
}
fn payload(data: Value) -> Message {
    Message::Text(data.to_string().into())
}

#[allow(clippy::too_many_arguments)]
pub fn serve(
    local: String,
    peer: String,
    targets: Vec<(i64, u32, String)>,
    control: bool,
    restore: bool,
    minutes: u64,
    lan: bool,
    rx: Receiver<Value>,
    tx: Sender<Value>,
) -> Result<(), String> {
    let local = local.parse::<Ipv4Addr>().map_err(|_| "本机 IPv4 无效")?;
    let peer = peer.parse::<Ipv4Addr>().map_err(|_| "对端 IPv4 无效")?;
    if !allowed(local, lan) || !allowed(peer, lan) || peer == local {
        return Err("请检查本机和对端网络地址".into());
    }
    serve_at(local, peer, targets, control, restore, minutes, lan, rx, tx)
}

pub fn serve_loopback(
    targets: Vec<(i64, u32, String)>,
    control: bool,
    restore: bool,
    minutes: u64,
    rx: Receiver<Value>,
    tx: Sender<Value>,
) -> Result<(), String> {
    serve_at(
        Ipv4Addr::LOCALHOST,
        Ipv4Addr::LOCALHOST,
        targets,
        control,
        restore,
        minutes,
        false,
        rx,
        tx,
    )
}

#[allow(clippy::too_many_arguments)]
fn serve_at(
    local: Ipv4Addr,
    peer: Ipv4Addr,
    targets: Vec<(i64, u32, String)>,
    control: bool,
    restore: bool,
    minutes: u64,
    lan: bool,
    rx: Receiver<Value>,
    tx: Sender<Value>,
) -> Result<(), String> {
    if targets.is_empty() || targets.len() > 32 || minutes > 1440 {
        return Err("请选择窗口和共享期限".into());
    }
    let port = if local.is_loopback() { 0 } else { 21129 };
    let listener = TcpListener::bind((local, port)).map_err(|_| "本机地址不可用或端口已被占用")?;
    listener
        .set_nonblocking(true)
        .map_err(|_| "监听初始化失败")?;
    let (config, pin) = if lan {
        let (cfg, pin) = tls(&local.to_string())?;
        (Some(cfg), pin)
    } else {
        (None, String::new())
    };
    let host = listener
        .local_addr()
        .map_err(|_| "无法确定监听端口")?
        .to_string();
    let origin = format!("{}://{host}", if lan { "https" } else { "http" });
    let token = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 24]>());
    let invite = format!("{origin}/#{token}{pin}");
    let access = Arc::new(Access {
        host,
        origin,
        token,
        config,
    });
    let mut windows = Vec::new();
    let mut captures = Vec::new();
    for (hwnd, pid, title) in targets {
        let capture = Capture::new(hwnd, pid, restore)?;
        let id = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 12]>());
        windows.push(
            json!({"id":id,"key":format!("{pid}-{hwnd}"),"title":title,"app":"Windows",
            "w":capture.w,"h":capture.h,"preview":false,"virtualDesktop":"","minimized":false}),
        );
        captures.push(capture);
    }
    if local.is_loopback() {
        tx.send(json!({"clipboard":invite}))
            .map_err(|_| "本机会话已退出")?;
    }
    let started = Instant::now();
    let time_left =
        || (minutes != 0).then(|| (minutes * 60).saturating_sub(started.elapsed().as_secs()));
    let catalog = |index: Option<usize>, pushing: bool| {
        payload(json!({"windows":windows,
        "active":index.map(|i|&windows[i]["id"]),"control":control,"restoreWindows":restore,
        "files":false,"clipboard":false,"hostName":"Windows","video":null,"pushing":pushing,
        "remaining":time_left()}))
    };
    let mut selected = (windows.len() == 1).then_some(0);
    let mut client: Option<Client> = None;
    let (incoming, queue) = mpsc::sync_channel::<Client>(1);
    let mut paused = false;
    let mut note = String::from("共享已开启");
    let mut last = Value::Null;
    let mut seen = Instant::now();
    let mut checked = Instant::now();
    'session: while time_left() != Some(0) {
        loop {
            let cmd = match rx.try_recv() {
                Ok(v) => v,
                Err(TryRecvError::Disconnected) => break 'session,
                Err(TryRecvError::Empty) => break,
            };
            match cmd["op"].as_str().unwrap_or_default() {
                "stop" => break 'session,
                "pause" => paused = !paused,
                "copy" => {
                    let _ = tx.send(json!({"clipboard":invite}));
                }
                "chat" => {
                    if let Some(ws) = &mut client {
                        let _ = ws.send(payload(json!({"chat":cmd["text"]})));
                    }
                }
                _ => {}
            }
        }
        let state = json!({"active":true,"ready":true,"connected":client.is_some(),"peer":peer.to_string(),
            "control":control,"paused":paused,"protect":false,"waiting":false,"note":note,
            "route":if lan {"lan"} else {"tail"}});
        if state != last {
            if tx.send(json!({"state":state})).is_err() {
                break;
            }
            last = state;
        }
        if checked.elapsed() >= Duration::from_secs(1) {
            for cap in &mut captures {
                cap.check()?;
            }
            checked = Instant::now();
        }
        if let Ok((stream, addr)) = listener.accept() {
            if addr.ip() == peer && Arc::strong_count(&access) < 13 {
                let a = access.clone();
                let ticket = incoming.clone();
                thread::spawn(move || {
                    if let Some(ws) = accept(stream, &a) {
                        if let Err(mpsc::TrySendError::Full(mut ws)) = ticket.try_send(ws) {
                            close(&mut ws, 4009);
                        }
                    }
                });
            }
        }
        if let Ok(mut ws) = queue.try_recv() {
            if client.is_some() {
                close(&mut ws, 4009);
            } else if ws.send(catalog(selected, false)).is_ok() {
                seen = Instant::now();
                client = Some(ws);
                note = "已连接".into();
            }
        }
        let Some(ws) = client.as_mut() else {
            thread::sleep(Duration::from_millis(10));
            continue;
        };
        if seen.elapsed() > Duration::from_secs(30) {
            client = None;
            note = "连接超时".into();
            continue;
        }
        let data: Value = match ws.read() {
            Ok(Message::Text(t)) => match serde_json::from_str(t.as_str()) {
                Ok(v) => v,
                Err(_) => {
                    client = None;
                    continue;
                }
            },
            Ok(Message::Ping(_) | Message::Pong(_)) => {
                seen = Instant::now();
                continue;
            }
            Err(tungstenite::Error::Io(ref e))
                if matches!(
                    e.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                continue
            }
            _ => {
                client = None;
                note = "连接已断开".into();
                continue;
            }
        };
        seen = Instant::now();
        let id = windows.iter().position(|w| w["id"] == data["id"]);
        let op = data["op"].as_str().unwrap_or_default();
        let reply = match op {
            "end" => break,
            "ping" => {
                payload(json!({"pong":data["t"],"mediaDelay":0,"protected":false,"paused":paused}))
            }
            "note" => {
                note = format!(
                    "对方：{}",
                    data["text"]
                        .as_str()
                        .unwrap_or_default()
                        .chars()
                        .take(256)
                        .collect::<String>()
                );
                continue;
            }
            "select" | "frame" => {
                let Some(i) = id else { continue };
                if op == "select" {
                    selected = Some(i);
                    if ws.send(catalog(selected, true)).is_err() {
                        client = None;
                        continue;
                    }
                }
                if selected != id {
                    continue;
                }
                if paused {
                    payload(json!({"paused":true}))
                } else {
                    let q = data["q"].as_u64().unwrap_or(77).clamp(30, 94) as u8;
                    let edge = data["maxEdge"].as_u64().unwrap_or(1760).clamp(320, 1760) as u32;
                    Message::Binary(captures[i].jpeg(q, edge)?.into())
                }
            }
            "tap" | "right" | "down" | "up" | "move" | "scroll" | "key" | "text" => {
                if control && !paused && id == selected {
                    if let Some(i) = id {
                        if captures[i].input(&data).is_err() {
                            captures[i].check()?;
                        }
                    }
                }
                continue;
            }
            _ => continue,
        };
        if ws.send(reply).is_err() {
            client = None;
            note = "连接已断开".into();
        }
    }
    if let Some(mut ws) = client {
        close(&mut ws, 4003);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn explicit_networks_only() {
        for address in [
            "0.0.0.0",
            "127.0.0.1",
            "192.0.2.10",
            "100.63.255.255",
            "100.128.0.0",
        ] {
            assert!(!allowed(address.parse().unwrap(), false));
            assert!(!allowed(address.parse().unwrap(), true));
        }
        for address in ["100.64.0.1", "100.127.254.1"] {
            assert!(allowed(address.parse().unwrap(), false));
            assert!(!allowed(address.parse().unwrap(), true));
        }
        for address in ["10.0.0.1", "172.31.0.1", "192.168.1.7"] {
            assert!(allowed(address.parse().unwrap(), true));
            assert!(!allowed(address.parse().unwrap(), false));
        }
    }
    #[test]
    fn session_token() {
        let token = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 24]>());
        assert_eq!(token.len(), 32);
        for prefix in ["", "app:", "app-avc:"] {
            assert!(authorized(&format!("{prefix}{token}"), &token));
        }
        assert!(!authorized(&format!("app:app:{token}"), &token));
        assert!(!authorized(&token[1..], &token));
    }
    #[test]
    fn fresh_certificate_pin() {
        let (_, first) = tls("192.168.1.2").unwrap();
        let (_, second) = tls("192.168.1.2").unwrap();
        assert_eq!(first.len(), 65);
        assert!(first.starts_with('.'));
        assert!(first[1..]
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()));
        assert_ne!(first, second);
    }

    #[test]
    fn authenticated_websocket_on_local_port() {
        use tungstenite::client::IntoClientRequest;
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let addr = listener.local_addr().unwrap();
        let origin = format!("http://{addr}");
        let token = URL_SAFE_NO_PAD.encode(rand::random::<[u8; 24]>());
        let access = Access {
            host: addr.to_string(),
            origin: origin.clone(),
            token: token.clone(),
            config: None,
        };
        let server = thread::spawn(move || {
            let socket = listener.accept().unwrap().0;
            let mut ws = accept(socket, &access).expect("local auth");
            ws.send(payload(json!({"ok":true}))).unwrap();
        });
        let socket = TcpStream::connect(addr).unwrap();
        socket
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let mut req = format!("ws://{addr}/session")
            .into_client_request()
            .unwrap();
        req.headers_mut().insert("Origin", origin.parse().unwrap());
        let (mut ws, _) = tungstenite::client(req, socket).unwrap();
        ws.send(Message::Text(format!("app-avc:{token}").into()))
            .unwrap();
        assert_eq!(ws.read().unwrap(), payload(json!({"ok":true})));
        server.join().unwrap();
    }
}
