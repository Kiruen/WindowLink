use anyhow::{ensure, Result};
use std::{ffi::c_void, mem::size_of, ptr::null_mut};
use windows_sys::Win32::{
    Foundation::{HWND, POINT, RECT},
    Graphics::Gdi::*,
    Storage::Xps::{PrintWindow, PW_CLIENTONLY},
    UI::{HiDpi::*, WindowsAndMessaging::*},
};

pub struct Target {
    tag: Vec<u16>,
    restore: bool,
    hwnd: HWND,
    process: u32,
    pub width: i32,
    pub height: i32,
    mouse: Option<POINT>,
    held: HWND,
    focus: HWND,
    dib: Option<CaptureBuffer>,
}

struct CaptureBuffer {
    dc: HDC,
    bitmap: HBITMAP,
    original: HGDIOBJ,
    pixels: *mut c_void,
    length: usize,
}

impl CaptureBuffer {
    fn new(width: i32, height: i32) -> Result<Self> {
        unsafe {
            let dc = CreateCompatibleDC(null_mut());
            ensure!(!dc.is_null(), "no memory DC");
            let mut buffer = Self {
                dc,
                bitmap: null_mut(),
                original: null_mut(),
                pixels: null_mut(),
                length: (width * height * 4) as usize,
            };
            let mut info = BITMAPINFO::default();
            info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
            info.bmiHeader.biWidth = width;
            info.bmiHeader.biHeight = -height;
            info.bmiHeader.biPlanes = 1;
            info.bmiHeader.biBitCount = 32;
            buffer.bitmap =
                CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut buffer.pixels, null_mut(), 0);
            ensure!(
                !buffer.bitmap.is_null() && !buffer.pixels.is_null(),
                "no window bitmap"
            );
            buffer.original = SelectObject(dc, buffer.bitmap);
            ensure!(!buffer.original.is_null(), "cannot select window bitmap");
            Ok(buffer)
        }
    }
}

impl Drop for CaptureBuffer {
    fn drop(&mut self) {
        unsafe {
            if !self.original.is_null() {
                SelectObject(self.dc, self.original);
            }
            if !self.bitmap.is_null() {
                DeleteObject(self.bitmap);
            }
            DeleteDC(self.dc);
        }
    }
}

fn size(hwnd: HWND) -> Result<(i32, i32)> {
    let mut rect = RECT::default();
    unsafe {
        ensure!(
            IsWindowVisible(hwnd) != 0 && IsIconic(hwnd) == 0,
            "window unavailable"
        );
        ensure!(GetClientRect(hwnd, &mut rect) != 0, "no client area");
    }
    Ok((rect.right, rect.bottom))
}

impl Target {
    pub fn open(id: usize, process: u32, restore: bool) -> Result<Self> {
        let hwnd = id as HWND;
        unsafe {
            SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let mut pid = 0;
            GetWindowThreadProcessId(hwnd, &mut pid);
            ensure!(
                pid == process
                    && pid != 0
                    && GetAncestor(hwnd, GA_ROOT) == hwnd
                    && hwnd != GetDesktopWindow()
                    && hwnd != GetShellWindow(),
                "invalid window"
            );
            let tag: Vec<u16> = format!("WindowLink.Capture.{}\0", std::process::id())
                .encode_utf16()
                .collect();
            background(hwnd, restore)?;
            let (width, height) = size(hwnd)?;
            ensure!(
                (32..=4096).contains(&width) && (32..=4096).contains(&height),
                "unsupported dimensions"
            );
            ensure!(
                SetPropW(hwnd, tag.as_ptr(), std::process::id() as _) != 0,
                "cannot mark this window"
            );
            Ok(Self {
                tag,
                restore,
                hwnd,
                process,
                width,
                height,
                mouse: inside(width / 2, height / 2, width, height),
                held: null_mut(),
                focus: hwnd,
                dib: None,
            })
        }
    }

    pub fn check(&self) -> Result<()> {
        ensure!(
            unsafe { GetPropW(self.hwnd, self.tag.as_ptr()) } as usize
                == std::process::id() as usize,
            "target closed"
        );
        background(self.hwnd, self.restore)?;
        ensure!(
            size(self.hwnd)? == (self.width, self.height),
            "target resized"
        );
        Ok(())
    }

    fn post(&self, dest: HWND, msg: u32, w: usize, l: isize) -> Result<()> {
        self.check()?;
        unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(dest, &mut pid);
            ensure!(
                pid == self.process && GetAncestor(dest, GA_ROOT) == self.hwnd,
                "input outside shared window"
            );
            ensure!(PostMessageW(dest, msg, w, l) != 0, "input rejected");
        }
        Ok(())
    }

    pub fn mouse(&mut self, mask: i32, x: i32, y: i32) -> Result<()> {
        let kind = mask & 7;
        if kind == 0 {
            if let Some(point) = inside(x, y, self.width, self.height) {
                self.mouse = Some(point);
            } else {
                self.cancel_drag();
                self.mouse = None;
            }
        }
        let Some(point) = self.mouse else {
            return Ok(());
        };
        self.check()?;
        let mut pos = point;
        let mut dest = self.hwnd;
        unsafe {
            ensure!(ClientToScreen(self.hwnd, &mut pos) != 0, "invalid position");
            let screen = pos;
            if !self.held.is_null() {
                dest = self.held;
                ensure!(ScreenToClient(dest, &mut pos) != 0, "invalid child");
            } else {
                // Always convert for the final destination, even in deeply
                // nested controls. Never post parent coordinates to a child.
                let mut remaining = 128;
                loop {
                    pos = screen;
                    ensure!(ScreenToClient(dest, &mut pos) != 0, "invalid child");
                    let child = ChildWindowFromPointEx(
                        dest,
                        pos,
                        CWP_SKIPDISABLED | CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT,
                    );
                    if child.is_null() || child == dest {
                        break;
                    }
                    ensure!(remaining > 0, "invalid child chain");
                    remaining -= 1;
                    dest = child;
                }
            }
            let btn = mask >> 3;
            match (kind, btn) {
                (0, _) => self.post(
                    dest,
                    WM_MOUSEMOVE,
                    (!self.held.is_null()) as usize,
                    packed(pos),
                ),
                (1, 2) => self.post(dest, WM_RBUTTONDOWN, 2, packed(pos)),
                (2, 2) => self.post(dest, WM_RBUTTONUP, 0, packed(pos)),
                (1, 1) => {
                    if !self.held.is_null() {
                        return Ok(());
                    }
                    if !button(dest) {
                        self.post(dest, WM_LBUTTONDOWN, 1, packed(pos))?;
                    }
                    self.focus = dest;
                    self.held = dest;
                    Ok(())
                }
                (2, 1) if !self.held.is_null() => {
                    self.held = null_mut();
                    if button(dest) {
                        let mut rect = RECT::default();
                        if GetClientRect(dest, &mut rect) != 0
                            && inside(pos.x, pos.y, rect.right, rect.bottom).is_some()
                        {
                            // Standard push buttons can take focus on BM_CLICK. Deliver their
                            // notification to the dialog; stateful controls need BM_CLICK.
                            let id = GetDlgCtrlID(dest);
                            if GetWindowLongW(dest, GWL_STYLE) & 0xf <= 1
                                && (1..=65535).contains(&id)
                                && GetParent(dest) == self.hwnd
                                && GetDlgItem(self.hwnd, id) == dest
                            {
                                return self.post(
                                    self.hwnd,
                                    WM_COMMAND,
                                    id as usize,
                                    dest as isize,
                                );
                            }
                            return self.post(dest, BM_CLICK, 0, 0);
                        }
                        return Ok(());
                    }
                    self.post(dest, WM_LBUTTONUP, 0, packed(pos))
                }
                (3 | 4, _) if y != 0 => {
                    let delta = if kind == 3 {
                        y.signum() * 120
                    } else {
                        y.clamp(-120, 120)
                    };
                    self.post(
                        dest,
                        WM_MOUSEWHEEL,
                        (delta as u16 as usize) << 16,
                        packed(screen),
                    )
                }
                _ => Ok(()),
            }
        }
    }

    fn cancel_drag(&mut self) {
        let held = std::mem::replace(&mut self.held, null_mut());
        if held.is_null() || button(held) {
            return;
        }
        // Ending a pipe while an Edit control holds capture must not leave
        // subsequent local mouse movement extending the remote selection.
        if let Some(mut pos) = self.mouse {
            unsafe {
                if ClientToScreen(self.hwnd, &mut pos) != 0 && ScreenToClient(held, &mut pos) != 0 {
                    let _ = self.post(held, WM_LBUTTONUP, 0, packed(pos));
                }
            }
        }
    }

    pub fn nav(&self, vk: usize) -> Result<()> {
        if matches!(vk, 33..=40 | 46) {
            self.post(self.focus, WM_KEYDOWN, vk, 1)?;
            self.post(self.focus, WM_KEYUP, vk, 0xc0000001u32 as isize)?;
        }
        Ok(())
    }

    pub fn text(&self, text: &str) -> Result<()> {
        for unit in text.encode_utf16().take(1024) {
            if unit >= 32 || matches!(unit, 8 | 10 | 13) {
                self.post(self.focus, WM_CHAR, unit as usize, 1)?;
            }
        }
        Ok(())
    }

    pub fn capture(&mut self) -> Result<&[u8]> {
        self.check()?;
        if self.dib.is_none() {
            self.dib = Some(CaptureBuffer::new(self.width, self.height)?);
        }
        let buffer = self
            .dib
            .as_ref()
            .ok_or_else(|| anyhow::anyhow!("window bitmap unavailable"))?;
        unsafe {
            // Some windows paint only part of the surface. Clear the reused DIB first.
            std::ptr::write_bytes(buffer.pixels.cast::<u8>(), 0, buffer.length);
            ensure!(
                PrintWindow(self.hwnd, buffer.dc, PW_CLIENTONLY | 2) != 0 && GdiFlush() != 0,
                "window capture refused"
            );
        }
        self.check()?;
        Ok(unsafe { std::slice::from_raw_parts(buffer.pixels.cast::<u8>(), buffer.length) })
    }
}

impl Drop for Target {
    fn drop(&mut self) {
        self.cancel_drag();
        unsafe {
            if GetPropW(self.hwnd, self.tag.as_ptr()) as usize == std::process::id() as usize {
                RemovePropW(self.hwnd, self.tag.as_ptr());
            }
        }
    }
}

fn background(hwnd: HWND, restore: bool) -> Result<()> {
    unsafe {
        if restore && IsIconic(hwnd) != 0 {
            ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            ensure!(
                SetWindowPos(
                    hwnd,
                    HWND_BOTTOM,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                ) != 0,
                "background restore failed"
            );
        }
    }
    Ok(())
}

fn button(hwnd: HWND) -> bool {
    let mut class = [0; 128];
    let n = unsafe { GetClassNameW(hwnd, class.as_mut_ptr(), class.len() as i32) };
    let name = String::from_utf16_lossy(&class[..n as usize]).to_ascii_lowercase();
    name == "button" || name.starts_with("windowsforms10.button.")
}

fn inside(x: i32, y: i32, width: i32, height: i32) -> Option<POINT> {
    ((0..width).contains(&x) && (0..height).contains(&y)).then_some(POINT { x, y })
}

fn packed(pos: POINT) -> isize {
    (pos.x as u16 as isize) | ((pos.y as u16 as isize) << 16)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_off_window_positions() {
        for (x, y) in [(-1, 0), (0, -1), (20, 10), (15, 40)] {
            assert!(inside(x, y, 20, 40).is_none());
        }
        assert!(inside(19, 39, 20, 40).is_some());
    }
}
