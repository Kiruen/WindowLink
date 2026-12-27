//! Rust console adapter for the existing private single-window capture pipe.
use serde_json::Value;
use std::{
    io::{self, BufRead, BufReader, Read, Write},
    os::windows::process::CommandExt,
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver, Sender},
    thread,
    time::Duration,
};
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, RECT},
    System::Threading::CREATE_NO_WINDOW,
    UI::WindowsAndMessaging::*,
};

type Entry = (i64, u32, String);
const HELPER: &str = "windowlink-capture.exe";
const CLOSED: &str = "共享窗口已关闭或采集失败";

fn entry(hwnd: HWND) -> Option<Entry> {
    let mut pid = 0;
    let mut title = [0u16; 512];
    let mut class = [0u16; 128];
    unsafe {
        if hwnd.is_null()
            || GetWindowThreadProcessId(hwnd, &mut pid) == 0
            || pid == 0
            || pid == std::process::id()
            || IsWindowVisible(hwnd) == 0
            || GetAncestor(hwnd, GA_ROOT) != hwnd
            || hwnd == GetDesktopWindow()
            || hwnd == GetShellWindow()
        {
            return None;
        }
        let n = GetClassNameW(hwnd, class.as_mut_ptr(), class.len() as i32);
        if n <= 0
            || matches!(
                String::from_utf16_lossy(&class[..n as usize]).as_str(),
                "Progman" | "WorkerW" | "Shell_TrayWnd" | "Shell_SecondaryTrayWnd"
            )
        {
            return None;
        }
        if IsIconic(hwnd) == 0 {
            let mut rect = RECT::default();
            if GetClientRect(hwnd, &mut rect) == 0
                || !(32..=4096).contains(&rect.right)
                || !(32..=4096).contains(&rect.bottom)
            {
                return None;
            }
        }
        let n = GetWindowTextW(hwnd, title.as_mut_ptr(), title.len() as i32);
        if n <= 0 {
            return None;
        }
        Some((
            hwnd as i64,
            pid,
            String::from_utf16_lossy(&title[..n as usize]),
        ))
    }
}

pub fn windows() -> Result<Vec<(i64, u32, String)>, String> {
    unsafe extern "system" fn visit(hwnd: HWND, ptr: LPARAM) -> i32 {
        if let Some(item) = entry(hwnd) {
            // EnumWindows visits synchronously and never retains the pointer.
            unsafe {
                (&mut *(ptr as *mut Vec<Entry>)).push(item);
            }
        }
        1
    }
    let mut result = Vec::<Entry>::new();
    if unsafe { EnumWindows(Some(visit), &mut result as *mut Vec<Entry> as LPARAM) } == 0 {
        return Err("无法读取窗口列表".into());
    }
    Ok(result)
}

fn helper() -> Result<PathBuf, String> {
    if let Ok(exe) = std::env::current_exe() {
        let sibling = exe.with_file_name(HELPER);
        if sibling.is_file() {
            return Ok(sibling);
        }
        // target/console/{debug,release}/windowlink.exe in a source checkout.
        if let Some(target) = exe.ancestors().nth(3).filter(|d| d.ends_with("target")) {
            let file = target.join("release").join(HELPER);
            if file.is_file() {
                return Ok(file);
            }
        }
    }
    #[cfg(test)]
    if let Some(root) = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent() {
        let file = root.join("target/release").join(HELPER);
        if file.is_file() {
            return Ok(file);
        }
    }
    Err("未找到 windowlink-capture.exe".into())
}

enum Request {
    Init,
    Frame(u8, u32),
    Input(String),
}

fn exchange(
    input: &mut impl Write,
    output: &mut impl BufRead,
    req: Request,
) -> io::Result<Vec<u8>> {
    match req {
        Request::Init => {
            let mut header = Vec::new();
            output.take(64).read_until(b'\n', &mut header)?;
            if !header.ends_with(b"\n") {
                return Err(io::ErrorKind::InvalidData.into());
            }
            Ok(header)
        }
        Request::Frame(quality, edge) => {
            writeln!(input, "jpeg {quality} {edge} {}", edge.min(1440))?;
            input.flush()?;
            let mut size = [0; 4];
            output.read_exact(&mut size)?;
            let n = u32::from_le_bytes(size) as usize;
            if !(1..=32 * 1024 * 1024).contains(&n) {
                return Err(io::ErrorKind::InvalidData.into());
            }
            let mut data = vec![0; n];
            output.read_exact(&mut data)?;
            Ok(data)
        }
        Request::Input(commands) => {
            // Input itself has no reply. A trailing check confirms all commands
            // were processed and leaves the next JPEG header aligned.
            input.write_all(commands.as_bytes())?;
            input.write_all(b"check\n")?;
            input.flush()?;
            let mut status = [0; 2];
            output.read_exact(&mut status)?;
            if &status != b"ok" {
                return Err(io::ErrorKind::InvalidData.into());
            }
            Ok(Vec::new())
        }
    }
}

fn commands(data: &Value, w: u32, h: u32) -> Result<String, String> {
    const INVALID: &str = "无效的窗口输入";
    let op = data["op"].as_str().ok_or(INVALID)?;
    match op {
        "key" => match data["key"].as_u64() {
            Some(code @ (33..=40 | 46)) => Ok(format!("key {code}\n")),
            _ => Err(INVALID.into()),
        },
        "text" => {
            let text = data["text"].as_str().ok_or(INVALID)?;
            if text.chars().take(513).count() > 512 {
                return Err(INVALID.into());
            }
            let mut codes = String::from("text");
            for ch in text.chars() {
                codes.push(' ');
                codes.push_str(&u32::from(ch).to_string());
            }
            Ok(codes + "\n")
        }
        _ => {
            let x = data["x"]
                .as_u64()
                .filter(|x| *x < u64::from(w))
                .ok_or(INVALID)?;
            let y = data["y"]
                .as_u64()
                .filter(|y| *y < u64::from(h))
                .ok_or(INVALID)?;
            let suffix = match op {
                "move" => "",
                "tap" => "mouse 9 0 0\nmouse 10 0 0\n",
                "right" => "mouse 17 0 0\nmouse 18 0 0\n",
                "down" => "mouse 9 0 0\n",
                "up" => "mouse 10 0 0\n",
                "scroll" => match data["dy"].as_f64() {
                    Some(dy) if dy > 0. => "mouse 3 0 1\n",
                    Some(dy) if dy < 0. => "mouse 3 0 -1\n",
                    _ => return Err(INVALID.into()),
                },
                _ => return Err(INVALID.into()),
            };
            Ok(format!("mouse 0 {x} {y}\n{suffix}"))
        }
    }
}

pub struct Capture {
    pub w: u32,
    pub h: u32,
    child: Child,
    tx: Option<Sender<Request>>,
    rx: Receiver<Vec<u8>>,
}

impl Capture {
    pub fn new(hwnd: i64, pid: u32, restore: bool) -> Result<Self, String> {
        if hwnd <= 0
            || !matches!(entry(hwnd as HWND), Some((id, owner, _)) if id==hwnd && owner==pid)
        {
            return Err("共享窗口已改变，请重新选择".into());
        }
        let child = Command::new(helper()?)
            .arg("--pipe")
            .arg(hwnd.to_string())
            .arg(pid.to_string())
            .arg(if restore { "restore" } else { "keep" })
            .creation_flags(CREATE_NO_WINDOW)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "无法启动采集程序")?;
        let (tx, requests) = mpsc::channel();
        let (replies, rx) = mpsc::channel();
        let mut cap = Self {
            w: 0,
            h: 0,
            child,
            tx: Some(tx),
            rx,
        };
        let mut input = cap.child.stdin.take().ok_or(CLOSED)?;
        let mut output = BufReader::new(cap.child.stdout.take().ok_or(CLOSED)?);
        thread::Builder::new()
            .name("windowlink-pipe".into())
            .spawn(move || {
                for req in requests {
                    let Ok(reply) = exchange(&mut input, &mut output, req) else {
                        break;
                    };
                    if replies.send(reply).is_err() {
                        break;
                    }
                }
            })
            .map_err(|_| CLOSED)?;
        let head = cap.request(Request::Init)?;
        let mut fields = std::str::from_utf8(&head)
            .map_err(|_| CLOSED)?
            .split_ascii_whitespace();
        let mut dimension = || {
            fields
                .next()?
                .parse::<u32>()
                .ok()
                .filter(|n| (32..=4096).contains(n))
        };
        cap.w = dimension().ok_or(CLOSED)?;
        cap.h = dimension().ok_or(CLOSED)?;
        Ok(cap)
    }

    fn request(&mut self, req: Request) -> Result<Vec<u8>, String> {
        self.tx
            .as_ref()
            .ok_or(CLOSED)?
            .send(req)
            .map_err(|_| CLOSED)?;
        self.rx.recv_timeout(Duration::from_secs(5)).map_err(|_| {
            // A late response cannot safely be matched to another command.
            self.tx.take();
            let _ = self.child.kill();
            let _ = self.child.wait();
            CLOSED.to_string()
        })
    }

    pub fn jpeg(&mut self, q: u8, edge: u32) -> Result<Vec<u8>, String> {
        self.request(Request::Frame(q.clamp(30, 94), edge.clamp(320, 1760)))
    }

    pub fn input(&mut self, data: &Value) -> Result<(), String> {
        self.request(Request::Input(commands(data, self.w, self.h)?))
            .map(drop)
    }

    pub fn check(&mut self) -> Result<(), String> {
        self.request(Request::Input(String::new())).map(drop)
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        self.tx.take();
        // Give the helper a chance to drop its HWND property on EOF.
        for _ in 0..10 {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(10));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn scoped_actions() {
        for bad in [
            json!({"op":"tap","x":-1,"y":1}),
            json!({"op":"move","x":2,"y":100}),
            json!({"op":"key","key":91}),
            json!({"op":"raw","x":2,"y":1}),
            json!({"op":"text","text":"a".repeat(513)}),
        ] {
            assert!(commands(&bad, 100, 100).is_err());
        }
        assert_eq!(
            commands(&json!({"op":"text","text":"A\n中"}), 100, 100).unwrap(),
            "text 65 10 20013\n"
        );
        assert_eq!(
            commands(&json!({"op":"tap","x":99,"y":0}), 100, 100).unwrap(),
            "mouse 0 99 0\nmouse 9 0 0\nmouse 10 0 0\n"
        );
    }
    #[test]
    fn bounded_roundtrip() {
        let mut commands = Vec::new();
        let mut data = &b"ok\x03\0\0\0abc\xff\xff\xff\xff"[..];
        exchange(&mut commands, &mut data, Request::Input(String::new())).unwrap();
        assert_eq!(
            exchange(&mut commands, &mut data, Request::Frame(70, 800)).unwrap(),
            b"abc"
        );
        assert_eq!(commands, b"check\njpeg 70 800 800\n");
        assert!(exchange(&mut commands, &mut data, Request::Frame(70, 800)).is_err());
    }
}
