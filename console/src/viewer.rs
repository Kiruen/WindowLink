//! Browser viewer entry point. No invitation data is needed by the local HTTP server.
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use serde_json::Value;
use std::{net::Ipv4Addr, sync::Mutex, thread};
use tiny_http::{Header, Method, Response, Server};
use url::Url;

const BAD_INVITE: &str = "邀请无效，请检查 Tailscale 或独立连接邀请";
const NO_SERVER: &str = "无法启动本机连接页面";
const CSP: &str = "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; \
    style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src wss: ws://127.0.0.1:*";

pub fn open_invite(link: &str) -> Result<(), String> {
    let link = link.trim();
    let target = if let Some(payload) = link.strip_prefix("wlrtc:") {
        if !valid_rtc(payload) {
            return Err(BAD_INVITE.into());
        }
        format!("http://{}/#{link}", viewer_addr()?)
    } else {
        tailscale(link).ok_or(BAD_INVITE)?
    };
    // Browser launch errors can contain the entire URL, including the fragment.
    webbrowser::open(&target).map_err(|_| "无法打开默认浏览器".into())
}

fn token_ok(token: &str) -> bool {
    token.len() == 32
        && token
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn tailscale(link: &str) -> Option<String> {
    let (addr, token) = link.strip_prefix("http://")?.split_once('#')?;
    let addr = addr.strip_suffix('/').unwrap_or(addr);
    let ip: Ipv4Addr = addr.strip_suffix(":21129")?.parse().ok()?;
    let [first, second, ..] = ip.octets();
    if first != 100 || !(64..=127).contains(&second) || !token_ok(token) {
        return None;
    }
    Some(format!("http://{ip}:21129/#{token}"))
}

fn signal_origin(raw: &str) -> bool {
    let Some((scheme, authority)) = raw.split_once("://") else {
        return false;
    };
    if authority.is_empty()
        || authority.ends_with(':')
        || authority.contains(['/', '\\', '@', '?', '#', '%'])
        || authority
            .chars()
            .any(|c| c.is_control() || c.is_whitespace())
    {
        return false;
    }
    let Ok(parsed) = Url::parse(raw) else {
        return false;
    };
    parsed.host().is_some()
        && parsed.port() != Some(0)
        && (scheme == "wss"
            || (scheme == "ws"
                && authority
                    .strip_prefix("127.0.0.1:")
                    .is_some_and(|digits| digits.bytes().all(|b| b.is_ascii_digit()))))
}

fn valid_rtc(payload: &str) -> bool {
    if payload.is_empty() || payload.len() > 2048 {
        return false;
    }
    let Ok(bytes) = URL_SAFE_NO_PAD.decode(payload) else {
        return false;
    };
    let Ok(Value::Object(fields)) = serde_json::from_slice::<Value>(&bytes) else {
        return false;
    };
    fields.len() == 4
        && fields
            .get("url")
            .and_then(Value::as_str)
            .is_some_and(signal_origin)
        && fields.get("room").and_then(Value::as_str).is_some_and(|r| {
            r.len() == 32
                && r.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        && fields
            .get("token")
            .and_then(Value::as_str)
            .is_some_and(token_ok)
        && fields.get("relay").is_some_and(Value::is_boolean)
}

fn asset(path: &str) -> Option<(&'static str, &'static [u8])> {
    const JS: &str = "text/javascript; charset=utf-8";
    const CSS: &str = "text/css; charset=utf-8";
    match path {
        "/" | "/index.html" => Some((
            "text/html; charset=utf-8",
            include_bytes!("../../index.html"),
        )),
        "/app.js" => Some((JS, include_bytes!("../../app.js"))),
        "/manager.js" => Some((JS, include_bytes!("../../manager.js"))),
        "/rtc.js" => Some((JS, include_bytes!("../../rtc.js"))),
        "/icons.js" => Some((
            JS,
            include_bytes!("../../node_modules/lucide/dist/umd/lucide.min.js"),
        )),
        "/app.css" => Some((CSS, include_bytes!("../../app.css"))),
        "/manager.css" => Some((CSS, include_bytes!("../../manager.css"))),
        _ => None,
    }
}

fn viewer_addr() -> Result<String, &'static str> {
    // One loopback-only listener for this process, shared by all viewer tabs.
    static ADDRESS: Mutex<Option<String>> = Mutex::new(None);
    let mut address = ADDRESS.lock().map_err(|_| NO_SERVER)?;
    if let Some(addr) = &*address {
        return Ok(addr.clone());
    }
    let server = Server::http("127.0.0.1:0").map_err(|_| NO_SERVER)?;
    let addr = server.server_addr().to_ip().ok_or(NO_SERVER)?.to_string();
    let expected = addr.clone();
    thread::Builder::new()
        .name("WindowLink viewer".into())
        .spawn(move || {
            for req in server.incoming_requests() {
                let mut hosts = req.headers().iter().filter(|h| h.field.equiv("Host"));
                if req.method() != &Method::Get
                    || hosts.next().map(|h| h.value.as_str()) != Some(&expected[..])
                    || hosts.next().is_some()
                {
                    let _ = req.respond(Response::empty(403));
                    continue;
                }
                let Some((mime, data)) = asset(req.url()) else {
                    let _ = req.respond(Response::empty(404));
                    continue;
                };
                let mut response = Response::from_data(data);
                for (name, value) in [
                    ("Content-Type", mime),
                    ("Content-Security-Policy", CSP),
                    ("Referrer-Policy", "no-referrer"),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Cache-Control", "no-store"),
                ] {
                    response
                        .add_header(Header::from_bytes(name.as_bytes(), value.as_bytes()).unwrap());
                }
                let _ = req.respond(response);
            }
        })
        .map_err(|_| NO_SERVER)?;
    *address = Some(addr.clone());
    Ok(addr)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{Read, Write},
        net::TcpStream,
        time::Duration,
    };

    #[test]
    fn tailscale_range_and_authority() {
        let token = "A".repeat(32);
        for ip in ["100.64.0.0", "100.127.255.255"] {
            assert!(tailscale(&format!("http://{ip}:21129/#{token}")).is_some());
        }
        for addr in [
            "100.63.255.255",
            "100.128.0.0",
            "192.168.1.1",
            "100.64.0.1@evil.test",
            "100.64.0.1/..",
        ] {
            assert!(tailscale(&format!("http://{addr}:21129/#{token}")).is_none());
        }
        assert!(tailscale(&format!("http://100.64.0.1:21129/?foo#{token}")).is_none());
        assert!(tailscale(&format!("http://100.64.0.1:21129/#{token}%")).is_none());
    }

    #[test]
    fn strict_rtc_payload() {
        let valid = serde_json::json!({"room":"a".repeat(32),"token":"_".repeat(32),"relay":true,"url":"wss://signal.example:443"});
        let encode = |obj: &Value| URL_SAFE_NO_PAD.encode(obj.to_string());
        assert!(valid_rtc(&encode(&valid)));
        assert!(signal_origin("ws://127.0.0.1:23456"));
        for url in [
            "ws://signal.example",
            "ws://127.1:123",
            "wss://user@host",
            "wss://host/?a",
            "wss://host#x",
            "wss://host:0",
        ] {
            assert!(!signal_origin(url));
        }
        for key in ["room", "token", "relay", "url", "extra"] {
            let mut changed = valid.clone();
            changed[key] = Value::Null;
            assert!(!valid_rtc(&encode(&changed)));
        }
        assert!(!valid_rtc("not-base64="));
    }

    #[test]
    fn loopback_assets_only() {
        let addr = viewer_addr().unwrap();
        assert_eq!(addr, viewer_addr().unwrap());
        assert!(addr.starts_with("127.0.0.1:"));
        let get = |host: &str, path: &str| {
            let mut stream = TcpStream::connect(&addr).unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(4)))
                .unwrap();
            write!(
                stream,
                "GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
            )
            .unwrap();
            let mut buf = String::new();
            stream.read_to_string(&mut buf).unwrap();
            buf
        };
        let response = get(&addr, "/");
        assert!(response.starts_with("HTTP/1.1 200"));
        assert!(response.contains(CSP) && response.contains("/rtc.js"));
        assert!(get("example.test", "/").starts_with("HTTP/1.1 403"));
        assert!(get(&addr, "/session").starts_with("HTTP/1.1 404"));
        assert!(get(&addr, "/../console/src/main.rs").starts_with("HTTP/1.1 404"));
    }
}
