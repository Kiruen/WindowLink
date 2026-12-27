use crate::window::Target;
use anyhow::{bail, ensure, Context, Result};
use std::io::{self, BufRead, Write};

// Private inherited pipes only. No network listener or arbitrary system messages.
pub fn run(mut target: Target) -> Result<()> {
    let mut out = io::stdout().lock();
    let mut encoder = crate::jpeg::FrameEncoder::default();
    let mut previous = Vec::new();
    let caps = if std::env::var_os("WINDOWLINK_PIPE_CAPS").is_some() {
        " changed"
    } else {
        ""
    };
    writeln!(out, "{} {}{}", target.width, target.height, caps)?;
    out.flush()?;
    for line in io::stdin().lock().lines() {
        let line = line?;
        let mut fields = line.split_ascii_whitespace();
        match fields.next() {
            Some("frame") => out.write_all(target.capture()?)?,
            Some("changed") => {
                let force = fields.next() == Some("force");
                let frame = target.capture()?;
                if !force && previous == frame {
                    out.write_all(&[0])?;
                } else {
                    out.write_all(&[1])?;
                    out.write_all(frame)?;
                    previous.clear();
                    previous.extend_from_slice(frame);
                }
            }
            Some("jpeg") => {
                let quality = fields.next().context("quality")?.parse()?;
                let max_width = fields.next().context("max width")?.parse()?;
                let max_height = fields.next().context("max height")?.parse()?;
                let (w, h) = (target.width as usize, target.height as usize);
                let jpeg =
                    encoder.encode(target.capture()?, w, h, (max_width, max_height), quality)?;
                out.write_all(&(jpeg.len() as u32).to_le_bytes())?;
                out.write_all(jpeg)?;
            }
            Some("mouse") => {
                let mask = fields.next().context("mask")?.parse()?;
                ensure!(matches!(mask, 0 | 9 | 10 | 17 | 18 | 3));
                let x = fields.next().context("x")?.parse()?;
                let y = fields.next().context("y")?.parse()?;
                target.mouse(mask, x, y)?;
            }
            Some("key") => target.nav(fields.next().context("key")?.parse()?)?,
            Some("text") => {
                let mut seq = String::new();
                for code in fields.take(512) {
                    seq.push(char::from_u32(code.parse()?).context("unicode")?);
                }
                target.text(&seq)?;
            }
            Some("check") => {
                target.check()?;
                out.write_all(b"ok")?;
            }
            _ => bail!("unexpected command"),
        }
        out.flush()?;
    }
    Ok(())
}
