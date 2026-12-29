//! Direct desktop viewer transport. The caller owns reconnects and frame pacing.
use crate::remote::Packet;
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use rustls::{
    client::{
        danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier},
        WebPkiServerVerifier,
    },
    crypto::{self, ring},
    pki_types::{CertificateDer, ServerName, UnixTime},
    ClientConfig, ClientConnection, DigitallySignedStruct, RootCertStore, SignatureScheme,
    StreamOwned,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    io::{self, Read, Write},
    net::{Ipv4Addr, TcpStream},
    sync::{
        mpsc::{Receiver, SyncSender, TryRecvError, TrySendError},
        Arc,
    },
    thread,
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use tungstenite::{
    client::{client_with_config, IntoClientRequest},
    protocol::WebSocketConfig,
    Message,
};

const INVALID: &str = "邀请无效，请检查地址和完整邀请码";
const LOST: &str = "连接已断开";
const TIMEOUT: &str = "远程设备响应超时";

struct Invite {
    ip: Ipv4Addr,
    token: String,
    pin: Option<String>,
}

pub(crate) fn validate(link: &str) -> Result<(), String> {
    parse(link).map(drop)
}

fn parse(link: &str) -> Result<Invite, String> {
    let link = link.trim();
    let url = url::Url::parse(link).map_err(|_| INVALID)?;
    let ip = url
        .host_str()
        .ok_or(INVALID)?
        .parse::<Ipv4Addr>()
        .map_err(|_| INVALID)?;
    let fragment = url.fragment().ok_or(INVALID)?;
    let origin = format!("{}://{ip}:21129", url.scheme());
    // Reject credentials, alternate numeric address formats, redirects and normalized paths.
    if link != format!("{origin}/#{fragment}") && link != format!("{origin}#{fragment}") {
        return Err(INVALID.into());
    }
    let [a, b, ..] = ip.octets();
    let (token, pin) = match url.scheme() {
        "http" if a == 100 && (64..=127).contains(&b) => (fragment, None),
        "https" if ip.is_private() => {
            let (token, pin) = fragment.split_once('.').ok_or(INVALID)?;
            if pin.len() != 64
                || !pin
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            {
                return Err(INVALID.into());
            }
            (token, Some(pin.to_owned()))
        }
        _ => return Err(INVALID.into()),
    };
    if token.len() != 32 || URL_SAFE_NO_PAD.decode(token).map_err(|_| INVALID)?.len() != 24 {
        return Err(INVALID.into());
    }
    Ok(Invite {
        ip,
        token: token.to_owned(),
        pin,
    })
}

struct Pinned(String);
impl std::fmt::Debug for Pinned {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Pinned")
    }
}
impl ServerCertVerifier for Pinned {
    fn verify_server_cert(
        &self,
        leaf: &CertificateDer<'_>,
        chain: &[CertificateDer<'_>],
        name: &ServerName<'_>,
        ocsp: &[u8],
        now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        let hash = format!("{:x}", Sha256::digest(leaf.as_ref()));
        if !bool::from(hash.as_bytes().ct_eq(self.0.as_bytes())) {
            return Err(rustls::Error::General("certificate pin mismatch".into()));
        }
        // Only the exact self-signed invitation leaf can anchor WebPKI's name and time checks.
        let mut roots = RootCertStore::empty();
        roots.add(leaf.clone().into_owned())?;
        let verifier = WebPkiServerVerifier::builder_with_provider(
            Arc::new(roots),
            Arc::new(ring::default_provider()),
        )
        .build()
        .map_err(|_| rustls::Error::General("invalid pinned certificate".into()))?;
        verifier.verify_server_cert(leaf, chain, name, ocsp, now)
    }
    fn verify_tls12_signature(
        &self,
        msg: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        crypto::verify_tls12_signature(
            msg,
            cert,
            dss,
            &ring::default_provider().signature_verification_algorithms,
        )
    }
    fn verify_tls13_signature(
        &self,
        msg: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        crypto::verify_tls13_signature(
            msg,
            cert,
            dss,
            &ring::default_provider().signature_verification_algorithms,
        )
    }
    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        ring::default_provider()
            .signature_verification_algorithms
            .supported_schemes()
    }
}

fn tls(ip: Ipv4Addr, pin: &str) -> Result<ClientConnection, String> {
    let cfg = ClientConfig::builder_with_provider(Arc::new(ring::default_provider()))
        .with_safe_default_protocol_versions()
        .map_err(|_| "TLS 协议不可用")?
        .dangerous()
        .with_custom_certificate_verifier(Arc::new(Pinned(pin.to_owned())))
        .with_no_client_auth();
    ClientConnection::new(Arc::new(cfg), ServerName::IpAddress(ip.into()))
        .map_err(|_| "TLS 初始化失败".into())
}

pub fn run(link: String, rx: Receiver<Value>, tx: SyncSender<Packet>) -> Result<(), String> {
    let invite = parse(&link)?;
    let socket = TcpStream::connect_timeout(&(invite.ip, 21129).into(), Duration::from_secs(4))
        .map_err(|_| "无法连接远程设备，请确认共享已开启")?;
    socket.set_nodelay(true).map_err(|_| LOST)?;
    socket
        .set_read_timeout(Some(Duration::from_secs(4)))
        .map_err(|_| LOST)?;
    socket
        .set_write_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| LOST)?;
    if let Some(pin) = &invite.pin {
        let mut conn = tls(invite.ip, pin)?;
        let mut socket = socket;
        conn.complete_io(&mut socket)
            .map_err(|_| "局域网 TLS 握手或证书校验失败，请获取新邀请")?;
        exchange(StreamOwned::new(conn, socket), |s| &s.sock, invite, rx, tx)
    } else {
        exchange(socket, |s| s, invite, rx, tx)
    }
}

fn exchange<S: Read + Write>(
    socket: S,
    handle: impl Fn(&S) -> &TcpStream,
    invite: Invite,
    rx: Receiver<Value>,
    tx: SyncSender<Packet>,
) -> Result<(), String> {
    let (scheme, ws_scheme) = if invite.pin.is_some() {
        ("https", "wss")
    } else {
        ("http", "ws")
    };
    let authority = format!("{}:21129", invite.ip);
    let mut req = format!("{ws_scheme}://{authority}/session")
        .into_client_request()
        .map_err(|_| INVALID)?;
    req.headers_mut().insert(
        "Origin",
        format!("{scheme}://{authority}")
            .parse()
            .map_err(|_| INVALID)?,
    );
    let config = WebSocketConfig::default()
        .max_message_size(Some(32 * 1024 * 1024))
        .max_frame_size(Some(32 * 1024 * 1024));
    // client_with_config performs a single upgrade on our connected socket; no proxy or redirects.
    let (mut ws, _) = client_with_config(req, socket, Some(config))
        .map_err(|_| "共享连接被拒绝或未授权此设备")?;
    ws.send(Message::Text(invite.token.into()))
        .map_err(|_| LOST)?;
    handle(ws.get_ref())
        .set_read_timeout(Some(Duration::from_millis(3)))
        .map_err(|_| LOST)?;
    let mut last = Instant::now();
    let mut pending = None;
    loop {
        for _ in 0..64 {
            match rx.try_recv() {
                Ok(v) => ws
                    .send(Message::Text(v.to_string().into()))
                    .map_err(|_| LOST)?,
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    let _ = ws.close(None);
                    return Ok(());
                }
            }
        }
        if last.elapsed() > Duration::from_secs(20) {
            return Err(TIMEOUT.into());
        }
        if let Some(packet) = pending.take() {
            match tx.try_send(packet) {
                Ok(()) => {}
                Err(TrySendError::Full(packet)) => {
                    pending = Some(packet);
                    thread::sleep(Duration::from_millis(5));
                    continue;
                }
                Err(TrySendError::Disconnected(_)) => {
                    let _ = ws.close(None);
                    return Ok(());
                }
            }
        }
        let frame = match ws.read() {
            Ok(msg) => msg,
            Err(tungstenite::Error::Io(err))
                if matches!(
                    err.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                continue
            }
            Err(_) => return Err(LOST.into()),
        };
        last = Instant::now();
        pending = match frame {
            Message::Text(text) => Some(Packet::Json(
                serde_json::from_str(text.as_str()).map_err(|_| "无法读取远程会话信息")?,
            )),
            Message::Binary(bytes) => Some(Packet::Jpeg(bytes.to_vec())),
            Message::Close(reason) => {
                let _ = ws.flush();
                return Err(match reason.map(|f| u16::from(f.code)) {
                    Some(4003) => "邀请已失效，请重新获取",
                    Some(4009) => "远程设备正被其他会话占用",
                    _ => LOST,
                }
                .into());
            }
            _ => None,
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn canonical_invites_only() {
        let token = URL_SAFE_NO_PAD.encode([44u8; 24]);
        let pin = "a".repeat(64);
        assert!(parse(&format!("http://100.64.0.2:21129/#{token}")).is_ok());
        assert!(parse(&format!("https://192.168.1.2:21129/#{token}.{pin}")).is_ok());
        for host in [
            "127.0.0.1",
            "192.168.1.2",
            "100.128.0.1",
            "example.org",
            "user@100.64.0.2",
            "100.64.0.02",
        ] {
            assert!(parse(&format!("http://{host}:21129/#{token}")).is_err());
        }
        for malformed in [
            format!("https://10.0.0.1:21129/#{token}"),
            format!("https://10.0.0.1:21129/#{token}.{pin}0"),
            format!("https://100.64.0.1:21129/#{token}.{pin}"),
            format!("http://100.64.0.1:21129/../#{token}"),
            format!("http://100.64.0.1:21129/?x#{token}"),
            format!("http://100.64.0.1:21129/#{token}="),
        ] {
            assert!(parse(&malformed).is_err());
        }
    }
    #[test]
    fn certificate_pin_and_ip_must_both_match() {
        let cert = rcgen::generate_simple_self_signed(vec!["192.168.1.2".to_owned()]).unwrap();
        let der = cert.cert.der();
        let pin = Pinned(format!("{:x}", Sha256::digest(der.as_ref())));
        let check = |allow: &Pinned, ip: &str| {
            allow.verify_server_cert(
                der,
                &[],
                &ServerName::try_from(ip).unwrap(),
                &[],
                UnixTime::now(),
            )
        };
        assert!(check(&pin, "192.168.1.2").is_ok());
        assert!(check(&pin, "192.168.1.3").is_err());
        assert!(check(&Pinned("a".repeat(64)), "192.168.1.2").is_err());
    }

    #[test]
    fn local_tls_viewer_roundtrip() {
        use rustls::{pki_types::PrivatePkcs8KeyDer, ServerConfig, ServerConnection};
        use serde_json::json;
        use std::net::TcpListener;
        use std::sync::mpsc;
        let cert = rcgen::generate_simple_self_signed(vec!["192.168.1.2".to_string()]).unwrap();
        let pin = format!("{:x}", Sha256::digest(cert.cert.der().as_ref()));
        let cfg = ServerConfig::builder_with_provider(Arc::new(ring::default_provider()))
            .with_safe_default_protocol_versions()
            .unwrap()
            .with_no_client_auth()
            .with_single_cert(
                vec![cert.cert.der().clone()],
                PrivatePkcs8KeyDer::from(cert.key_pair.serialize_der()).into(),
            )
            .unwrap();
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let addr = listener.local_addr().unwrap();
        let token = URL_SAFE_NO_PAD.encode([33u8; 24]);
        let invite = parse(&format!("https://192.168.1.2:21129/#{token}.{pin}")).unwrap();
        let server = thread::spawn(move || {
            let (socket, _) = listener.accept().unwrap();
            socket
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let conn = ServerConnection::new(Arc::new(cfg)).unwrap();
            let mut ws = tungstenite::accept(StreamOwned::new(conn, socket)).unwrap();
            assert!(matches!(ws.read(),Ok(Message::Text(t)) if t.as_str()==token));
            ws.send(Message::Text("{}".into())).unwrap();
            assert!(matches!(ws.read(),Ok(Message::Text(t)) if t.contains("frame")));
            ws.send(Message::Binary(vec![1, 2, 3].into())).unwrap();
            assert!(matches!(ws.read(), Ok(Message::Close(_))));
        });
        let (send, rx) = mpsc::channel();
        let (tx, events) = mpsc::sync_channel(1);
        let client = thread::spawn(move || {
            let socket = TcpStream::connect(addr).unwrap();
            socket
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let stream = StreamOwned::new(tls(invite.ip, &pin).unwrap(), socket);
            exchange(stream, |s| &s.sock, invite, rx, tx)
        });
        let timeout = Duration::from_secs(5);
        assert!(matches!(events.recv_timeout(timeout), Ok(Packet::Json(_))));
        send.send(json!({"op":"frame"})).unwrap();
        assert!(matches!(events.recv_timeout(timeout),Ok(Packet::Jpeg(jpeg)) if jpeg==[1,2,3]));
        drop(send);
        client.join().unwrap().unwrap();
        server.join().unwrap();
    }
}
