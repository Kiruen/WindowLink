use anyhow::{ensure, Result};
use jpeg_encoder::{ColorType, Encoder};

#[derive(Default)]
pub struct FrameEncoder {
    pixels: Vec<u8>,
    packet: Vec<u8>,
}

impl FrameEncoder {
    pub fn encode(
        &mut self,
        bgra: &[u8],
        width: usize,
        height: usize,
        bounds: (usize, usize),
        quality: u8,
    ) -> Result<&[u8]> {
        ensure!(bounds.0 > 0 && bounds.1 > 0 && (1..=100).contains(&quality));
        ensure!(bgra.len() == width * height * 4);
        let ratio = (bounds.0 as f64 / width as f64)
            .min(bounds.1 as f64 / height as f64)
            .min(1.0);
        let w = ((width as f64 * ratio).round() as usize).max(1);
        let h = ((height as f64 * ratio).round() as usize).max(1);
        let data = if (w, h) == (width, height) {
            bgra
        } else {
            self.pixels.resize(w * h * 4, 0);
            // Area averaging keeps small text legible in the window picker.
            for y in 0..h {
                let y0 = y * height / h;
                let y1 = (y + 1) * height / h;
                for x in 0..w {
                    let x0 = x * width / w;
                    let x1 = (x + 1) * width / w;
                    let mut sum = [0u32; 3];
                    for row in y0..y1 {
                        let start = (row * width + x0) * 4;
                        for pixel in bgra[start..start + (x1 - x0) * 4].chunks_exact(4) {
                            for c in 0..3 {
                                sum[c] += u32::from(pixel[c]);
                            }
                        }
                    }
                    let count = ((x1 - x0) * (y1 - y0)) as u32;
                    for (c, total) in sum.iter().enumerate() {
                        self.pixels[(y * w + x) * 4 + c] = (total / count) as u8;
                    }
                }
            }
            &self.pixels
        };
        self.packet.clear();
        Encoder::new(&mut self.packet, quality).encode(
            data,
            w as u16,
            h as u16,
            ColorType::Bgra,
        )?;
        Ok(&self.packet)
    }
}
