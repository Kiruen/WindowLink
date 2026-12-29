//! One process per remote desktop, with isolated input and connection state.
mod transport;
use super::*;
use crate::remote_input::RemoteInput;
use std::io::Read;
use std::time::{Duration, Instant};
pub use transport::Packet;
use transport::{connect, Connection, Update};

fn cursor(s: &str) -> CursorIcon {
    match s {
        "text" => CursorIcon::Text,
        "pointer" => CursorIcon::PointingHand,
        "ew-resize" => CursorIcon::ResizeHorizontal,
        "ns-resize" => CursorIcon::ResizeVertical,
        "nwse-resize" => CursorIcon::ResizeNwSe,
        "nesw-resize" => CursorIcon::ResizeNeSw,
        "crosshair" => CursorIcon::Crosshair,
        "move" => CursorIcon::Move,
        "wait" => CursorIcon::Wait,
        "not-allowed" => CursorIcon::NotAllowed,
        _ => CursorIcon::Default,
    }
}

pub fn run() -> eframe::Result {
    let mut line = String::new();
    if std::io::stdin()
        .lock()
        .take(16384)
        .read_line(&mut line)
        .is_err()
    {
        return Ok(());
    }
    let Ok(config) = serde_json::from_str::<Value>(&line) else {
        return Ok(());
    };
    let link = if on(&config["pipe"]) {
        None
    } else {
        Some(text(&config["link"]).to_owned())
    };
    let name = text(&config["name"]).chars().take(80).collect::<String>();
    let title = format!(
        "{} · WindowLink",
        if name.is_empty() {
            "远程控制"
        } else {
            &name
        }
    );
    let opts = eframe::NativeOptions {
        viewport: ViewportBuilder::default()
            .with_inner_size([1120., 720.])
            .with_min_inner_size([720., 400.]),
        ..Default::default()
    };
    eframe::run_native(
        &title,
        opts,
        Box::new(move |cc| {
            setup(&cc.egui_ctx);
            Ok(Box::new(Viewer::new(&cc.egui_ctx, link)))
        }),
    )
}

struct Viewer {
    tools: SessionTools,
    link: Option<String>,
    conn: Connection,
    route: String,
    windows: Vec<Value>,
    active: String,
    pending: Option<String>,
    input: RemoteInput,
    shape: CursorIcon,
    texture: Option<TextureHandle>,
    allowed: bool,
    readonly: bool,
    paused: bool,
    protected: bool,
    online: bool,
    inflight: bool,
    notice: String,
    error: String,
    zoom: f32,
    offset: Vec2,
    fullscreen: bool,
    quality: usize,
    started: Instant,
    last_ping: Instant,
    last_count: Instant,
    frames: u32,
    fps: u32,
    rtt: u64,
}

#[derive(Default)]
struct SessionTools {
    filter: String,
    displays: bool,
    previous: String,
    pinned: bool,
    pixels: bool,
    clipboard: bool,
    draft: String,
    clip_request: Option<Instant>,
    expiry: Option<Instant>,
    last_frame: Option<Instant>,
    confirm: Option<String>,
}

impl SessionTools {
    fn stalled(&self) -> bool {
        self.last_frame.is_some_and(|t| t.elapsed().as_secs() >= 3)
    }
}

const QUALITY: [(&str, u8, u32); 3] = [("流畅", 58, 1024), ("均衡", 79, 1440), ("高清", 91, 1760)];
impl Viewer {
    fn new(ctx: &Context, link: Option<String>) -> Self {
        let now = Instant::now();
        let route = match link.as_deref() {
            Some(s) if s.starts_with("https:") => "局域网",
            Some(_) => "Tailscale",
            None => "独立穿透",
        }
        .to_string();
        Self {
            conn: connect(ctx, link.clone()),
            tools: Default::default(),
            link,
            route,
            windows: vec![],
            active: String::new(),
            pending: None,
            input: RemoteInput::default(),
            shape: CursorIcon::Default,
            texture: None,
            allowed: false,
            readonly: false,
            paused: false,
            protected: false,
            online: false,
            inflight: false,
            notice: String::new(),
            error: String::new(),
            zoom: 1.,
            offset: Vec2::ZERO,
            fullscreen: false,
            quality: 2,
            started: now,
            last_ping: now,
            last_count: now,
            frames: 0,
            fps: 0,
            rtt: 0,
        }
    }

    fn reset_target(&mut self) {
        self.tools.last_frame = None;
        self.tools.pixels = false;
        self.tools.clip_request = None;
        self.input = RemoteInput::default();
        self.shape = CursorIcon::Default;
        self.texture = None;
        self.zoom = 1.;
        self.offset = Vec2::ZERO;
        self.inflight = false;
    }

    fn send(&mut self, msg: Value) {
        if self.conn.send.send(msg).is_err() {
            self.fail("连接中断，请重连");
        }
    }

    fn fail(&mut self, reason: &str) {
        self.tools.draft.clear();
        self.tools.confirm = None;
        self.error = reason.to_owned();
        self.online = false;
        self.reset_target();
        self.active.clear();
        self.pending = None;
        self.windows.clear();
    }

    fn request(&mut self, id: String, select: bool, confirm: bool) {
        let (_, q, edge) = QUALITY[self.quality];
        let op = if select { "select" } else { "frame" };
        if select {
            self.pending = Some(id.clone());
            self.notice.clear();
        }
        self.inflight = true;
        self.send(json!({"op":op,"id":id,"q":q,"maxEdge":edge,"switchDesktop":confirm}));
    }

    fn info(&mut self, ctx: &Context, v: Value) {
        if let Some(reason) = v["transportError"].as_str() {
            self.fail(reason);
            return;
        }
        if !self.error.is_empty() {
            return;
        }
        if let Some(path) = v["route"].as_str() {
            self.route = if path == "relay" {
                "TURN 中继"
            } else {
                "ICE 直连"
            }
            .into();
        }
        if let Some(notice) = v["notice"].as_str() {
            self.notice = notice.into();
        }
        if let Some(clip) = v["clip"].as_str() {
            if self
                .tools
                .clip_request
                .take()
                .is_some_and(|t| t.elapsed().as_secs() < 5)
                && self.tools.clipboard
                && !self.paused
                && ctx.input(|i| i.focused)
            {
                ctx.copy_text(clip.chars().take(1024).collect());
                self.notice = "已复制到本机".into();
            }
        }
        if v["selectionRejected"].is_string() {
            self.pending = None;
            self.inflight = false;
        }
        if let Some(t) = v["pong"].as_u64() {
            self.rtt = (self.started.elapsed().as_millis() as u64).saturating_sub(t);
            self.protected = on(&v["protected"]);
        }
        if let Some(paused) = v["paused"].as_bool() {
            self.paused = paused;
            if paused {
                self.inflight = false;
                self.texture = None;
            }
        }
        if let Some(shape) = v["cursorShape"].as_str() {
            if text(&v["id"]) == self.active {
                self.shape = cursor(shape);
            }
        }
        if let Some(windows) = v["windows"].as_array() {
            let initial = !self.online;
            self.online = true;
            self.windows = windows.clone();
            self.allowed = on(&v["control"]);
            self.tools.clipboard = on(&v["clipboard"]);
            self.tools.expiry = v["remaining"]
                .as_u64()
                .and_then(|s| Instant::now().checked_add(Duration::from_secs(s)));
            if initial && !text(&v["hostName"]).is_empty() {
                ctx.send_viewport_cmd(ViewportCommand::Title(format!(
                    "{} · WindowLink",
                    text(&v["hostName"])
                )));
            }
            let id = text(&v["active"]);
            if self.active != id {
                self.tools.previous = self.active.clone();
                self.reset_target();
                self.active = id.into();
            }
            if on(&v["pushing"]) {
                self.pending = None;
                self.inflight = true;
            } else if self
                .pending
                .as_ref()
                .is_some_and(|p| !windows.iter().any(|w| w["id"] == *p))
            {
                self.pending = None;
                self.inflight = false;
            }
            if initial && id.is_empty() {
                if let Some(w) = windows
                    .iter()
                    .find(|w| on(&w["desktop"]))
                    .or_else(|| windows.first())
                {
                    self.request(text(&w["id"]).to_string(), true, false);
                }
            }
        }
    }

    fn receive(&mut self, ctx: &Context) {
        for _ in 0..32 {
            match self.conn.recv.try_recv() {
                Ok(Update::Info(v)) => self.info(ctx, v),
                Ok(Update::Image(img)) => {
                    if self.pending.is_some() || self.paused || self.active.is_empty() {
                        continue;
                    }
                    self.inflight = false;
                    if let Some(img) = img {
                        if let Some(texture) = &mut self.texture {
                            texture.set(img, TextureOptions::LINEAR);
                        } else {
                            self.texture =
                                Some(ctx.load_texture("screen", img, TextureOptions::LINEAR));
                        }
                        self.frames += 1;
                        self.tools.last_frame = Some(Instant::now());
                    } else {
                        self.fail("无法解码远程画面");
                    }
                }
                Err(mpsc::TryRecvError::Disconnected) => {
                    if self.error.is_empty() {
                        self.fail("远程连接已断开");
                    }
                    break;
                }
                Err(_) => break,
            }
        }
        if self.last_count.elapsed() >= Duration::from_secs(1) {
            self.fps =
                (self.frames as f32 / self.last_count.elapsed().as_secs_f32()).round() as u32;
            self.frames = 0;
            self.last_count = Instant::now();
        }
        if self.online {
            if self.last_ping.elapsed() >= Duration::from_secs(1) {
                self.last_ping = Instant::now();
                self.send(json!({"op":"ping","t":self.started.elapsed().as_millis() as u64}));
            }
            if !ctx.input(|i| i.viewport().minimized == Some(true))
                && !self.inflight
                && !self.paused
                && self.pending.is_none()
                && !self.active.is_empty()
            {
                self.request(self.active.clone(), false, false);
            }
        }
    }

    fn toolbar(&mut self, ui: &mut Ui) {
        ui.spacing_mut().item_spacing.x = 6.;
        ui.spacing_mut().button_padding.x = 7.;
        ui.add(glyph("Monitor", GREEN, 20.));
        let title = self
            .windows
            .iter()
            .find(|w| w["id"] == self.active)
            .map_or("选择窗口", |w| text(&w["title"]));
        let mut choice = None;
        ui.add_enabled_ui(self.pending.is_none() && !self.windows.is_empty(), |ui| {
            ComboBox::from_id_salt("target")
                .width((ui.available_width() - 500.).clamp(120., 380.))
                .truncate()
                .selected_text(title)
                .show_ui(ui, |ui| {
                    ui.set_max_width(485.);
                    ui.add(
                        TextEdit::singleline(&mut self.tools.filter)
                            .hint_text("搜索标题或应用")
                            .desired_width(210.),
                    );
                    ui.checkbox(&mut self.tools.displays, "仅显示器");
                    if let Some(prev) = self.windows.iter().find(|w| w["id"] == self.tools.previous)
                    {
                        if ui.button("返回上个窗口").clicked() {
                            choice = Some((
                                self.tools.previous.clone(),
                                !text(&prev["virtualDesktop"]).is_empty(),
                            ));
                        }
                    }
                    let query = self.tools.filter.trim().to_lowercase();
                    for w in &self.windows {
                        if self.tools.displays && !on(&w["desktop"])
                            || ![&w["title"], &w["app"]]
                                .iter()
                                .any(|s| text(s).to_lowercase().contains(&query))
                        {
                            continue;
                        }
                        let label = if text(&w["virtualDesktop"]).is_empty() {
                            text(&w["title"]).to_owned()
                        } else {
                            format!(
                                "切换到 {} · {}",
                                text(&w["virtualDesktop"]),
                                text(&w["title"])
                            )
                        };
                        if ui.selectable_label(w["id"] == self.active, label).clicked() {
                            choice = Some((
                                text(&w["id"]).to_string(),
                                !text(&w["virtualDesktop"]).is_empty(),
                            ));
                        }
                    }
                });
        });
        if let Some((id, confirm)) = choice {
            if confirm {
                self.tools.confirm = Some(id);
            } else {
                self.request(id, true, false);
            }
        }
        ui.menu_image_button(glyph("Settings2", MUTED, 18.), |ui| {
            if ui.checkbox(&mut self.tools.pinned, "窗口置顶").changed() {
                ui.ctx()
                    .send_viewport_cmd(ViewportCommand::WindowLevel(if self.tools.pinned {
                        WindowLevel::AlwaysOnTop
                    } else {
                        WindowLevel::Normal
                    }));
            }
            ui.checkbox(&mut self.tools.pixels, "原始像素 1:1");
            ui.separator();
            ui.add_enabled_ui(self.online && !self.paused, |ui| {
                if ui
                    .add_enabled(self.tools.clipboard, Button::new("取回远端剪贴板"))
                    .clicked()
                {
                    self.tools.clip_request = Some(Instant::now());
                    self.send(json!({"op":"clipGet"}));
                    ui.close_menu();
                }
                ui.add(
                    TextEdit::singleline(&mut self.tools.draft)
                        .hint_text("输入或粘贴文本")
                        .char_limit(256),
                );
                ui.add_enabled_ui(!self.tools.draft.trim().is_empty(), |ui| {
                    if ui
                        .add_enabled(
                            self.tools.clipboard && self.allowed && !self.readonly,
                            Button::new("写入远端剪贴板"),
                        )
                        .clicked()
                    {
                        self.send(json!({"op":"clipPut","text":self.tools.draft}));
                        self.tools.draft.clear();
                        ui.close_menu();
                    }
                    if ui.button("发送消息").clicked() {
                        self.send(json!({"op":"note","text":self.tools.draft}));
                        self.tools.draft.clear();
                        ui.close_menu();
                    }
                });
                if self.allowed
                    && !self.readonly
                    && !self.protected
                    && self
                        .windows
                        .iter()
                        .any(|w| w["id"] == self.active && on(&w["desktop"]))
                {
                    if ui.button("切换远端应用").clicked() {
                        self.send(json!({"op":"shortcut","key":"switch","id":self.active}));
                        ui.close_menu();
                    }
                }
            });
        });
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if ui
                .add(Button::image(glyph("Unplug", RED, 19.)).frame(false))
                .on_hover_text("断开本次连接")
                .clicked()
            {
                ui.ctx().send_viewport_cmd(ViewportCommand::Close);
            }
            ui.separator();
            let (icon, hint) = if self.fullscreen {
                ("Minimize", "退出全屏")
            } else {
                ("Maximize", "全屏")
            };
            if tool(ui, icon, hint) || ui.input_mut(|i| i.consume_key(Modifiers::NONE, Key::F11)) {
                self.fullscreen = !self.fullscreen;
                ui.ctx()
                    .send_viewport_cmd(ViewportCommand::Fullscreen(self.fullscreen));
            }
            if tool(ui, "Scan", "适应窗口") {
                self.tools.pixels = false;
                self.zoom = 1.;
            }
            if tool(ui, "ZoomIn", "放大") {
                self.tools.pixels = false;
                self.zoom = (self.zoom * 1.25).min(4.);
            }
            ui.add_sized([45., 30.], Label::new(format!("{:.0}%", self.zoom * 100.)));
            if tool(ui, "ZoomOut", "缩小") {
                self.tools.pixels = false;
                self.zoom = (self.zoom / 1.25).max(1.);
            }
            ui.separator();
            ComboBox::from_id_salt("quality")
                .width(74.)
                .selected_text(QUALITY[self.quality].0)
                .show_ui(ui, |ui| {
                    for (i, (label, _, _)) in QUALITY.iter().enumerate() {
                        ui.selectable_value(&mut self.quality, i, *label);
                    }
                });
            let control = self.allowed && !self.readonly;
            let (name, icon, color) = if control {
                ("控制", "MousePointer2", GREEN)
            } else {
                ("只读", "Eye", MUTED)
            };
            if ui
                .add_enabled(
                    self.allowed,
                    Button::image_and_text(
                        glyph(icon, color, 17.),
                        RichText::new(name).color(color),
                    )
                    .fill(if control { ACTIVE } else { SURFACE }),
                )
                .on_hover_text("切换控制与只读")
                .clicked()
            {
                self.readonly = !self.readonly;
            }
        });
    }

    fn display(&mut self, ui: &mut Ui) {
        let area = ui.max_rect();
        if let Some(texture) = &self.texture {
            let native = texture.size_vec2();
            let dims = area.size() / native;
            if self.tools.pixels {
                self.zoom = 1. / (ui.ctx().pixels_per_point() * dims.x.min(dims.y));
            }
            if ui.rect_contains_pointer(area) && !ui.memory(|m| m.any_popup_open()) {
                if let (Some(pos), delta) = ui.input(|i| (i.pointer.hover_pos(), i.zoom_delta())) {
                    if delta != 1. {
                        self.tools.pixels = false;
                        let z = (self.zoom * delta).clamp(1., 4.);
                        let anchor = pos - area.center();
                        self.offset = anchor + (self.offset - anchor) * (z / self.zoom);
                        self.zoom = z;
                    }
                }
            }
            let extent = native * dims.x.min(dims.y) * self.zoom;
            if self.zoom > 1.
                && ui.rect_contains_pointer(area)
                && ui.input(|i| i.pointer.middle_down())
            {
                self.offset += ui.input(|i| i.pointer.delta());
            }
            let limit = ((extent - area.size()) * 0.5).max(Vec2::ZERO);
            self.offset = self.offset.clamp(-limit, limit);
            let image = Rect::from_center_size(area.center() + self.offset, extent);
            let response = ui.allocate_rect(area, Sense::hover());
            ui.painter().image(
                texture.id(),
                image,
                Rect::from_min_max(Pos2::ZERO, pos2(1., 1.)),
                Color32::WHITE,
            );
            let enabled = self.allowed
                && !self.readonly
                && !self.protected
                && self.pending.is_none()
                && !self.tools.stalled()
                && self.tools.confirm.is_none();
            if enabled && response.hovered() && ui.rect_contains_pointer(image) {
                ui.ctx().set_cursor_icon(self.shape);
            }
            let mut size = [0; 2];
            if let Some(w) = self.windows.iter().find(|w| w["id"] == self.active) {
                size = [
                    w["w"].as_u64().unwrap_or(0) as u32,
                    w["h"].as_u64().unwrap_or(0) as u32,
                ];
            }
            for mut msg in self.input.events(ui, image, size, enabled) {
                msg["id"] = json!(self.active);
                self.send(msg);
            }
        } else {
            ui.vertical_centered(|ui| {
                ui.add_space((area.height() * 0.5 - 48.).max(0.));
                if !self.error.is_empty() {
                    ui.colored_label(RED, &self.error);
                    if action(ui, "重新连接", "RefreshCw", true) {
                        self.error.clear();
                        self.notice.clear();
                        self.paused = false;
                        self.protected = false;
                        if self.link.is_some() {
                            self.conn = connect(ui.ctx(), self.link.clone());
                        } else {
                            self.send(json!({"op":"reconnect"}));
                        }
                    }
                } else if self.paused {
                    ui.label("对方已暂停共享");
                } else if self.online && self.active.is_empty() && self.pending.is_none() {
                    ui.label("请选择共享窗口");
                } else {
                    ui.spinner();
                    ui.label(if self.online {
                        "正在接收画面"
                    } else {
                        "正在连接"
                    });
                }
            });
        }
    }
}

impl eframe::App for Viewer {
    fn update(&mut self, ctx: &Context, _: &mut eframe::Frame) {
        self.receive(ctx);
        if let Some(id) = self.tools.confirm.clone() {
            Window::new("切换远端虚拟桌面？")
                .collapsible(false)
                .resizable(false)
                .anchor(Align2::CENTER_CENTER, Vec2::ZERO)
                .show(ctx, |ui| {
                    ui.horizontal(|ui| {
                        if ui.button("取消").clicked() {
                            self.tools.confirm = None;
                        }
                        if ui.button("确认切换").clicked() {
                            self.tools.confirm = None;
                            self.request(id, true, true);
                        }
                    });
                });
        }
        ctx.request_repaint_after(Duration::from_millis(250));
        TopBottomPanel::top("tools")
            .exact_height(52.)
            .show(ctx, |ui| {
                ui.horizontal_centered(|ui| self.toolbar(ui));
            });
        TopBottomPanel::bottom("status")
            .exact_height(30.)
            .show(ctx, |ui| {
                ui.horizontal_centered(|ui| {
                    ui.add(glyph(
                        "Signal",
                        if self.online { GREEN } else { MUTED },
                        16.,
                    ));
                    ui.colored_label(MUTED, &self.route);
                    if self.online {
                        ui.separator();
                        ui.colored_label(MUTED, format!("{} ms    {} FPS", self.rtt, self.fps));
                        if let Some(end) = self.tools.expiry {
                            let s = end.saturating_duration_since(Instant::now()).as_secs();
                            ui.colored_label(
                                if s < 60 { RED } else { MUTED },
                                format!("剩余 {}:{:02}", s / 60, s % 60),
                            );
                        }
                        if self.tools.stalled() && !self.paused {
                            ui.colored_label(RED, "画面停滞，已暂停输入");
                        } else if self.protected {
                            ui.colored_label(RED, "前台保护中");
                        } else if !self.notice.is_empty() {
                            ui.add(Label::new(RichText::new(&self.notice).color(RED)).truncate());
                        }
                    }
                });
            });
        CentralPanel::default()
            .frame(Frame::NONE.fill(Color32::from_gray(10)))
            .show(ctx, |ui| self.display(ui));
    }
}
