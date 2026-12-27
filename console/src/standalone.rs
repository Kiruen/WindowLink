//! Desktop-only runtime: no Python interpreter, system-wide hook or background daemon.
use crate::{capture, native_host, rtc_native, viewer};
use serde_json::{json, Value};
use std::{
    env,
    os::windows::process::CommandExt,
    process::Command,
    sync::mpsc::{channel, Receiver, Sender},
    thread,
};

fn inventory() -> Value {
    let data = Command::new("tailscale")
        .args(["status", "--json"])
        .creation_flags(0x08000000)
        .output()
        .ok()
        .and_then(|out| serde_json::from_slice::<Value>(&out.stdout).ok())
        .unwrap_or_default();
    let mut peers = json!({});
    if let Some(map) = data["Peer"].as_object() {
        for p in map.values() {
            if let (Some(true), Some(ip)) = (p["Online"].as_bool(), p["TailscaleIPs"][0].as_str()) {
                peers[ip] = p["HostName"].clone();
            }
        }
    }
    json!({"windows":true,"name":env::var("COMPUTERNAME").unwrap_or_default(),"local":data["Self"]["TailscaleIPs"][0],"peers":peers,"devices":crate::phone::devices()})
}

pub fn run(requests: Receiver<Value>, ui: Sender<Value>) {
    let mut info = Value::Null;
    let mut windows = Vec::new();
    let mut host: Option<Sender<Value>> = None;
    let mut phone: Option<Sender<Value>> = None;
    let signal = env::var("WINDOWLINK_SIGNAL_URL").unwrap_or_default();
    let _ = ui.send(json!({"state":{"signal":signal,"note":"就绪"}}));
    for msg in requests {
        let action = msg["op"].as_str().unwrap_or_default();
        let note = |s: &str| {
            let _ = ui.send(json!({"note":s}));
        };
        match action {
            "mirror" => {
                if phone
                    .as_ref()
                    .is_some_and(|t| t.send(json!({"op":"ping"})).is_ok())
                {
                    continue;
                }
                if !info["devices"]
                    .as_array()
                    .is_some_and(|items| items.contains(&msg["serial"]))
                {
                    note("请选择已授权的 ADB 设备");
                    continue;
                }
                let (tx, rx) = channel();
                phone = Some(tx);
                let out = ui.clone();
                thread::spawn(move || {
                    let _ = out.send(json!({"mirror":true,"note":"等待手机确认"}));
                    let result = crate::phone::run(msg, rx, out.clone());
                    let _ = out.send(
                        json!({"mirror":false,"note":result.err().unwrap_or("协助已结束".into())}),
                    );
                });
            }
            "key" | "mirror_stop" => {
                if let Some(tx) = &phone {
                    let _ = tx.send(msg);
                }
            }
            "refresh" => {
                info = inventory();
                let _ = ui.send(json!({"info":info}));
            }
            "join" => {
                let result = viewer::open_invite(msg["link"].as_str().unwrap_or_default().trim());
                note(
                    result
                        .as_ref()
                        .err()
                        .map(String::as_str)
                        .unwrap_or("已打开远程会话"),
                );
            }
            "targets" => match capture::windows() {
                Ok(items) => {
                    windows = items;
                    let labels: Vec<_> = windows.iter().map(|w| json!([w.0, w.2])).collect();
                    let _ = ui.send(json!({"targets":labels}));
                }
                Err(e) => note(&e),
            },
            "start" => {
                if host
                    .as_ref()
                    .is_some_and(|t| t.send(json!({"op":"ping"})).is_ok())
                {
                    continue;
                }
                let flag = |k: &str| msg[k].as_bool() == Some(true);
                let (lan, rtc, control, restore, relay) = (
                    flag("lan"),
                    flag("rtc"),
                    flag("control"),
                    flag("restore"),
                    flag("relay"),
                );
                let minutes = msg["minutes"].as_u64().unwrap_or(30);
                let peer = msg["peer"].as_str().unwrap_or_default().to_string();
                if !lan && !rtc && info["peers"][&peer].is_null() {
                    note("请重新选择在线设备");
                    continue;
                }
                let local = if lan { &msg["local"] } else { &info["local"] }
                    .as_str()
                    .unwrap_or_default()
                    .to_string();
                let Some(ids) = msg["targets"].as_array() else {
                    continue;
                };
                let chosen: Vec<_> = windows
                    .iter()
                    .filter(|w| ids.iter().any(|i| i.as_i64() == Some(w.0)))
                    .cloned()
                    .collect();
                if chosen.len() != ids.len() || chosen.is_empty() {
                    note("请重新选择共享窗口");
                    continue;
                }
                let (tx, rx) = channel();
                host = Some(tx);
                let out = ui.clone();
                let url = signal.clone();
                thread::spawn(move || {
                    let result = if rtc {
                        rtc_native::serve(chosen, control, restore, minutes, relay, rx, out.clone())
                    } else {
                        native_host::serve(
                            local,
                            peer,
                            chosen,
                            control,
                            restore,
                            minutes,
                            lan,
                            rx,
                            out.clone(),
                        )
                    };
                    let _=out.send(json!({"state":{"signal":url,"note":result.err().unwrap_or("共享已结束".into())}}));
                });
            }
            _ => {
                if let Some(tx) = &host {
                    let _ = tx.send(msg);
                }
            }
        }
    }
}
