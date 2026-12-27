mod jpeg;
mod pipe;
mod window;
use windows_sys::Win32::UI::HiDpi::{
    SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
fn main() -> anyhow::Result<()> {
    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
    let args: Vec<_> = std::env::args().skip(1).collect();
    anyhow::ensure!(args.len() == 4 && args[0] == "--pipe");
    pipe::run(window::Target::open(
        args[1].parse()?,
        args[2].parse()?,
        args[3] == "restore",
    )?)
}
