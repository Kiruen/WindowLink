//! Transport workers and bounded, ordered image decoding for a single remote window.
use eframe::egui;
use image::{codecs::jpeg::JpegDecoder, DynamicImage, ImageDecoder, Limits};
use serde_json::{json, Value};
use std::{
    io::{self, Cursor, Read, Write},
    sync::mpsc,
    thread,
};

const MAX_PACKET: usize = 32 * 1024 * 1024;
const MAX_PIXELS: u64 = 4096 * 2160;

pub enum Packet {
    Json(Value),
    Jpeg(Vec<u8>),
}

pub enum Update {
    Info(Value),
    Image(Option<egui::ColorImage>),
}

pub struct Connection {
    pub send: mpsc::Sender<Value>,
    pub recv: mpsc::Receiver<Update>,
}

fn decode(bytes: Vec<u8>) -> Option<egui::ColorImage> {
    if bytes.len() > MAX_PACKET {
        return None;
    }
    let mut decoder = JpegDecoder::new(Cursor::new(bytes)).ok()?;
    let (w, h) = decoder.dimensions();
    if w == 0 || h == 0 || u64::from(w) * u64::from(h) > MAX_PIXELS {
        return None;
    }
    let mut limits = Limits::default();
    limits.max_image_width = Some(4096);
    limits.max_image_height = Some(4096);
    limits.max_alloc = Some(64 * 1024 * 1024);
    decoder.set_limits(limits).ok()?;
    let rgb = DynamicImage::from_decoder(decoder).ok()?.into_rgb8();
    Some(egui::ColorImage::from_rgb(
        [w as usize, h as usize],
        rgb.as_raw(),
    ))
}

fn read_packet(input: &mut impl Read) -> io::Result<Packet> {
    let mut length = [0; 4];
    input.read_exact(&mut length)?;
    let size = u32::from_be_bytes(length) as usize;
    if !(1..=MAX_PACKET).contains(&size) {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut bytes = vec![0; size];
    input.read_exact(&mut bytes)?;
    if bytes.starts_with(&[0xff, 0xd8]) {
        Ok(Packet::Jpeg(bytes))
    } else {
        serde_json::from_slice(&bytes)
            .map(Packet::Json)
            .map_err(|_| io::ErrorKind::InvalidData.into())
    }
}

fn pipe(commands: mpsc::Receiver<Value>, tx: mpsc::SyncSender<Packet>) -> Result<(), String> {
    thread::spawn(move || {
        for msg in commands {
            let mut output = io::stdout().lock();
            if writeln!(output, "{msg}")
                .and_then(|_| output.flush())
                .is_err()
            {
                break;
            }
        }
    });
    // Lock the shared buffered stdin again, preserving bytes after the launch line.
    let mut input = io::stdin().lock();
    loop {
        let packet = read_packet(&mut input).map_err(|_| "本机会话管道已断开")?;
        if tx.send(packet).is_err() {
            return Ok(());
        }
    }
}

pub fn connect(ctx: &egui::Context, link: Option<String>) -> Connection {
    let (send, commands) = mpsc::channel();
    let (tx, packets) = mpsc::sync_channel(2);
    let (updates, recv) = mpsc::sync_channel(1);
    let ctx = ctx.clone();
    thread::spawn(move || {
        for packet in packets {
            let update = match packet {
                Packet::Json(value) => Update::Info(value),
                Packet::Jpeg(bytes) => Update::Image(decode(bytes)),
            };
            if updates.send(update).is_err() {
                break;
            }
            ctx.request_repaint();
        }
    });
    thread::spawn(move || {
        let result = match link {
            Some(link) => crate::direct::run(link, commands, tx.clone()),
            None => pipe(commands, tx.clone()),
        };
        if let Err(error) = result {
            let _ = tx.send(Packet::Json(json!({"transportError":error})));
        }
    });
    Connection { send, recv }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ordered_pipe_frames_and_size_limits() {
        let mut bytes = Cursor::new(b"\x00\x00\x00\x02{}\x00\x00\x00\x02\xff\xd8\xff\xff\xff\xff");
        assert!(matches!(read_packet(&mut bytes), Ok(Packet::Json(_))));
        assert!(matches!(read_packet(&mut bytes), Ok(Packet::Jpeg(_))));
        assert!(read_packet(&mut bytes).is_err());
        assert!(decode(vec![0xff, 0xd8]).is_none());
    }
}
