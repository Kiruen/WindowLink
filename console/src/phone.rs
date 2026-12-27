//! One attended scrcpy session over an already-authorized ADB transport.
use serde_json::{json, Value};
use std::{
    env,
    ffi::OsString,
    io::{ErrorKind, Read, Write},
    net::{Ipv4Addr, TcpStream},
    process::{Child, Command, Stdio},
    sync::mpsc::{Receiver, Sender, TryRecvError},
    thread,
    time::{Duration, Instant},
};

fn adb_path() -> OsString {
    env::var_os("ADB").unwrap_or_else(|| "adb".into())
}

fn command(path: OsString) -> Command {
    let mut cmd = Command::new(path);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    cmd
}

struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn adb(args: &[&str]) -> Result<String, String> {
    let mut p = Process(
        command(adb_path())
            .args(args)
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|_| "未找到 ADB")?,
    );
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(4) {
        if let Ok(Some(status)) = p.0.try_wait() {
            if !status.success() {
                return Err("ADB 操作失败".into());
            }
            let mut result = String::new();
            p.0.stdout
                .take()
                .ok_or("ADB 无响应")?
                .read_to_string(&mut result)
                .map_err(|_| "ADB 输出无效")?;
            return Ok(result);
        }
        thread::sleep(Duration::from_millis(20));
    }
    Err("ADB 操作超时".into())
}

pub fn devices() -> Vec<String> {
    adb(&["devices"])
        .unwrap_or_default()
        .lines()
        .filter_map(|line| line.strip_suffix("\tdevice"))
        .filter(|s| !s.is_empty() && !s.starts_with('-') && !s.contains(char::is_whitespace))
        .map(str::to_owned)
        .collect()
}

fn heartbeat(stream: &mut TcpStream) -> Result<(), String> {
    let mut reply = [255];
    stream
        .write_all(&[0])
        .and_then(|_| stream.read_exact(&mut reply))
        .map_err(|_| "手机已断开")?;
    if reply != [0] {
        return Err("手机已撤销授权".into());
    }
    Ok(())
}

pub fn run(msg: Value, rx: Receiver<Value>, ui: Sender<Value>) -> Result<(), String> {
    let serial = msg["serial"].as_str().ok_or("请选择已授权设备")?;
    if msg["op"] != "mirror" || !devices().iter().any(|s| s == serial) {
        return Err("设备未授权".into());
    }
    let control = msg["control"] == true;
    let sound = msg["sound"] == true;
    let (edge, fps) = match msg["quality"].as_u64() {
        Some(1) => ("1920", "60"),
        Some(2) => ("800", "20"),
        _ => ("1280", "30"),
    };
    let note = |s: &str| ui.send(json!({"note":s})).map_err(|_| "窗口已关闭");
    note("等待手机确认本次协助")?;
    let port = adb(&[
        "-s",
        serial,
        "forward",
        "tcp:0",
        "localabstract:io.windowlink.mobile.assist",
    ])?
    .trim()
    .parse::<u16>()
    .map_err(|_| "ADB 转发失败")?;
    let connected =
        TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_secs(2));
    adb(&["-s", serial, "forward", "--remove", &format!("tcp:{port}")])?;
    let denied = "手机未授权，请先在手机开启「接受电脑协助」";
    let mut socket = connected.map_err(|_| denied)?;
    socket
        .set_read_timeout(Some(Duration::from_millis(200)))
        .map_err(|_| denied)?;
    socket
        .set_write_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| denied)?;
    socket
        .write_all(&[u8::from(control) | (u8::from(sound) << 1)])
        .map_err(|_| denied)?;
    let start = Instant::now();
    loop {
        match rx.try_recv() {
            Err(TryRecvError::Disconnected) => return Ok(()),
            Ok(v) if v["op"] == "mirror_stop" => return Ok(()),
            _ => {}
        }
        if start.elapsed() > Duration::from_secs(32) {
            return Err(denied.into());
        }
        let mut answer = [0];
        match socket.read_exact(&mut answer) {
            Ok(()) if answer == [1] => break,
            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => continue,
            _ => return Err(denied.into()),
        }
    }
    socket
        .set_read_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| denied)?;
    heartbeat(&mut socket)?;
    let mut cmd = command(env::var_os("SCRCPY").unwrap_or_else(|| "scrcpy".into()));
    cmd.env("ADB", adb_path()).args([
        "-s",
        serial,
        "-m",
        edge,
        "--max-fps",
        fps,
        "--no-clipboard-autosync",
        "--window-title=WindowLink / Android",
    ]);
    if !control {
        cmd.arg("--no-control");
    } else if msg["awake"] == true {
        cmd.arg("--stay-awake");
    }
    if !sound {
        cmd.arg("--no-audio");
    }
    let mut mirror = Process(cmd.spawn().map_err(|_| "未找到 scrcpy")?);
    note(if control {
        "投屏中 · 可操作"
    } else {
        "投屏中 · 只读"
    })?;
    loop {
        if let Some(status) = mirror.0.try_wait().map_err(|_| "投屏进程异常")? {
            return if status.success() {
                Ok(())
            } else {
                Err("投屏失败，请检查 scrcpy".into())
            };
        }
        let event = match rx.recv_timeout(Duration::from_millis(500)) {
            Ok(v) if v["op"] == "mirror_stop" => return Ok(()),
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => return Ok(()),
            Ok(v) => Some(v),
            Err(_) => None,
        };
        heartbeat(&mut socket)?;
        if let Some(v) = event.filter(|v| control && v["op"] == "key" && v["serial"] == serial) {
            if let Some(code @ (3 | 4 | 24 | 25 | 187)) = v["code"].as_u64() {
                adb(&[
                    "-s",
                    serial,
                    "shell",
                    "input",
                    "keyevent",
                    &code.to_string(),
                ])?;
            }
        }
    }
}
