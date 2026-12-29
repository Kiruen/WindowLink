//! Open a native viewer without putting invitation credentials on the command line.
use serde_json::json;
use std::{
    env,
    io::Write,
    process::{Command, Stdio},
    thread,
};

const OPEN_FAILED: &str = "无法打开远程窗口";

fn invitation(link: &str) -> Result<String, String> {
    let link = link.trim();
    if link.starts_with("wlrtc:") {
        return Err("独立穿透邀请需要 WindowLink 完整客户端".into());
    }
    crate::direct::validate(link)?;
    Ok(format!("{}\n", json!({"link":link})))
}

pub fn open_invite(link: &str) -> Result<(), String> {
    let payload = invitation(link)?;
    let mut child = Command::new(env::current_exe().map_err(|_| OPEN_FAILED)?)
        .arg("--remote")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| OPEN_FAILED)?;
    let mut stdin = child.stdin.take();
    if !stdin
        .as_mut()
        .is_some_and(|pipe| pipe.write_all(payload.as_bytes()).is_ok())
    {
        let _ = child.kill();
        let _ = child.wait();
        return Err(OPEN_FAILED.into());
    }
    drop(stdin);
    thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn direct_launch_has_one_json_line() {
        let link = format!(
            "https://192.168.1.2:21129/#{}.{}",
            "A".repeat(32),
            "d".repeat(64)
        );
        let payload = invitation(&format!(" {link}\r\n")).unwrap();
        assert_eq!(payload, format!("{}\n", json!({"link":link})));
    }

    #[test]
    fn invalid_or_unsupported_invites_do_not_launch() {
        assert!(invitation("wlrtc:invalid")
            .unwrap_err()
            .contains("完整客户端"));
        assert!(invitation("https://example.invalid/").is_err());
    }
}
