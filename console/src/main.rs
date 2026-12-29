#![windows_subsystem = "windows"]

#[cfg(windows)]
mod capture;
mod direct;
#[cfg(windows)]
mod native_host;
#[cfg(windows)]
mod phone;
mod remote;
mod remote_input;
#[cfg(windows)]
mod rtc_native;
#[cfg(windows)]
mod standalone;
mod viewer;

use eframe::egui::*;
use serde_json::{json, Value};

use std::{
    collections::{BTreeMap, BTreeSet},
    io::{BufRead, Write},
    sync::mpsc,
    thread,
};

const BG: Color32 = Color32::from_rgb(23, 25, 29);
const SURFACE: Color32 = Color32::from_rgb(34, 37, 43);
const INK: Color32 = Color32::from_rgb(237, 240, 245);
const MUTED: Color32 = Color32::from_rgb(164, 171, 185);
const GREEN: Color32 = Color32::from_rgb(124, 226, 193);
const ACTIVE: Color32 = Color32::from_rgb(36, 69, 62);
const RED: Color32 = Color32::from_rgb(255, 145, 138);
const LINE: Color32 = Color32::from_rgb(52, 56, 65);

fn setup(ctx: &Context) {
    egui_extras::install_image_loaders(ctx);
    let mut fonts = FontDefinitions::default();
    for path in [
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ] {
        if let Ok(data) = std::fs::read(path) {
            let mut font = FontData::from_owned(data);
            if path.contains("NotoSansCJK") {
                font.index = 2;
            }
            fonts.font_data.insert("CJK".into(), font.into());
            fonts
                .families
                .get_mut(&FontFamily::Proportional)
                .unwrap()
                .push("CJK".into());
            break;
        }
    }
    ctx.set_fonts(fonts);
    ctx.style_mut(|s| {
        s.visuals = Visuals::dark();
        s.visuals.panel_fill = BG;
        s.visuals.window_fill = SURFACE;
        s.visuals.extreme_bg_color = SURFACE;
        s.visuals.selection.bg_fill = ACTIVE;
        s.visuals.selection.stroke = Stroke::new(2_f32, GREEN);
        s.visuals.override_text_color = Some(INK);
        s.visuals.widgets.inactive.bg_fill = SURFACE;
        s.visuals.widgets.inactive.weak_bg_fill = SURFACE;
        s.visuals.widgets.inactive.bg_stroke = Stroke::new(1_f32, LINE);
        s.visuals.widgets.hovered.bg_stroke = Stroke::new(1_f32, GREEN);
        s.spacing.interact_size.y = 34.;
        s.spacing.item_spacing = vec2(10., 9.);
        s.spacing.button_padding = vec2(12., 6.);
        for key in [TextStyle::Body, TextStyle::Button] {
            s.text_styles.insert(key, FontId::proportional(15.));
        }
    });
}

fn glyph(name: &str, c: Color32, size: f32) -> Image<'static> {
    static DATA: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    let source = DATA
        .get_or_init(|| serde_json::from_str(include_str!("../../desktop_icons.json")).unwrap());
    let shapes = source[name].as_str().unwrap();
    let color = format!("#{:02x}{:02x}{:02x}", c.r(), c.g(), c.b());
    let svg = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="48" height="48" stroke="{color}" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round">{shapes}</svg>"#
    );
    Image::from_bytes(format!("bytes://{name}{color}.svg"), svg.into_bytes())
        .fit_to_exact_size(Vec2::splat(size))
}
fn action(ui: &mut Ui, title: &str, icon: &str, primary: bool) -> bool {
    let color = if primary { BG } else { INK };
    let button = Button::image_and_text(
        glyph(icon, color, 18.),
        RichText::new(title).color(color).size(15.),
    )
    .corner_radius(6.);
    ui.add_sized(
        [if primary { 130. } else { 112. }, 42.],
        if primary { button.fill(GREEN) } else { button },
    )
    .clicked()
}
fn tool(ui: &mut Ui, name: &str, hint: &str) -> bool {
    ui.add(Button::image(glyph(name, MUTED, 19.)).frame(false))
        .on_hover_text(hint)
        .clicked()
}
fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}
fn on(v: &Value) -> bool {
    v.as_bool().unwrap_or(false)
}
fn title(ui: &mut Ui, label: &str) {
    ui.label(RichText::new(label).size(21.).strong());
}
fn sub(ui: &mut Ui, label: &str) {
    ui.label(RichText::new(label).size(14.).color(MUTED));
}
fn divider(ui: &mut Ui) {
    let (rect, _) = ui.allocate_exact_size(vec2(ui.available_width(), 1.), Sense::hover());
    ui.painter().rect_filled(rect, 0., LINE);
}

fn matches_words(value: &str, query: &str) -> bool {
    let value = value.to_lowercase();
    query
        .split_whitespace()
        .all(|word| value.contains(&word.to_lowercase()))
}

fn invite_type(link: &str) -> &'static str {
    let link = link.trim();
    if link.starts_with("wlrtc:") {
        "独立穿透"
    } else if link.starts_with("https://") {
        "局域网"
    } else if link.starts_with("http://") {
        "Tailscale"
    } else {
        "未知格式"
    }
}

#[derive(Default)]
struct Panel {
    info: Value,
    state: Value,
    page: usize,
    invite: String,
    peer: String,
    lan: bool,
    local: String,
    addr: String,
    rtc: bool,
    relay: bool,
    full: bool,
    targets: BTreeMap<i64, String>,
    selected: BTreeMap<i64, String>,
    dialog: String,
    query: String,
    device_filter: usize,
    sort_by_ip: bool,
    pinned: BTreeSet<String>,
    target_query: String,
    selected_only: bool,
    focus_search: bool,
    focus_invite: bool,
    duration: usize,
    control: bool,
    restore: bool,
    remember: bool,
    clip: bool,
    protect: bool,
    chat: String,
    serial: String,
    phone_control: bool,
    mirroring: bool,
    sound: bool,
    awake: bool,
    profile: usize,
    note: String,
    rx: Option<mpsc::Receiver<Value>>,
    native: Option<mpsc::Sender<Value>>,
    preview: bool,
    frames: u32,
}
impl Panel {
    fn new(ctx: &Context, preview: bool) -> Self {
        setup(ctx);
        let mut app = Self {
            preview,
            duration: 1,
            ..Default::default()
        };
        if preview {
            app.info = json!({"name":"Studio PC","local":"100.64.0.1","windows":true,"peers":{"100.64.0.2":"Workstation","100.64.0.3":"Android"}});
            return app;
        }
        let (tx, rx) = mpsc::channel();
        app.rx = Some(rx);
        #[cfg(windows)]
        if !std::env::args().any(|a| a == "--pipe") {
            let (commands, requests) = mpsc::channel();
            app.native = Some(commands);
            thread::spawn(move || standalone::run(requests, tx));
            app.send(json!({"op":"refresh"}));
            return app;
        }
        let ctx = ctx.clone();
        thread::spawn(move || {
            for line in std::io::stdin().lock().lines().map_while(Result::ok) {
                if let Ok(v) = serde_json::from_str(&line) {
                    if tx.send(v).is_err() {
                        return;
                    }
                    ctx.request_repaint();
                }
            }
            ctx.send_viewport_cmd(ViewportCommand::Close);
        });
        app.send(json!({"op":"refresh"}));
        app
    }
    fn send(&self, msg: Value) {
        if let Some(tx) = &self.native {
            let _ = tx.send(msg);
            return;
        }
        if !self.preview {
            let mut out = std::io::stdout().lock();
            let _ = writeln!(out, "{msg}");
            let _ = out.flush();
        }
    }
    fn receive(&mut self, ctx: &Context) {
        while let Some(v) = self.rx.as_ref().and_then(|r| r.try_recv().ok()) {
            if let Some(note) = v["note"].as_str() {
                self.note = note.to_owned();
            }
            if let Some(active) = v["mirror"].as_bool() {
                self.mirroring = active;
            }
            if v["info"].is_object() {
                self.info = v["info"].clone();
                self.pinned.retain(|ip| self.info["peers"][ip].is_string());
                if self.info["peers"][&self.peer].is_null() {
                    self.peer.clear();
                }
                if !self.info["devices"]
                    .as_array()
                    .is_some_and(|a| a.iter().any(|s| s == &self.serial))
                {
                    self.serial.clear();
                }
            }
            if v["trusted"].is_array() {
                self.info["trusted"] = v["trusted"].clone();
            }
            if v["state"].is_object() {
                self.state = v["state"].clone();
                self.note = text(&self.state["note"]).to_owned();
                if !on(&self.state["active"]) {
                    self.chat.clear();
                }
            }
            if let Some(items) = v["targets"].as_array() {
                self.targets = items
                    .iter()
                    .filter_map(|x| Some((x[0].as_i64()?, x[1].as_str()?.to_owned())))
                    .collect();
                self.selected.retain(|h, n| self.targets.get(h) == Some(n));
                self.target_query.clear();
                self.selected_only = false;
                self.dialog = "pick".into();
            }
            if let Some(link) = v["clipboard"].as_str() {
                ctx.copy_text(link.to_owned());
                self.note = "已复制邀请链接".into();
            }
            if on(&v["focus"]) {
                ctx.send_viewport_cmd(ViewportCommand::Minimized(false));
                ctx.send_viewport_cmd(ViewportCommand::Focus);
            }
        }
    }
    fn rail(&mut self, ui: &mut Ui) {
        ui.add_space(14.);
        ui.horizontal(|ui| {
            ui.add_space(2.);
            ui.add(glyph("PanelsTopLeft", GREEN, 29.));
            ui.label(RichText::new("WindowLink").size(22.).strong());
        });
        ui.add_space(37.);
        for (i, (name, icon)) in [
            ("远程协助", "Monitor"),
            ("我的设备", "Network"),
            ("手机投屏", "Smartphone"),
            ("共享设置", "Settings2"),
        ]
        .iter()
        .enumerate()
        {
            if i == 3 {
                ui.add_space(14.);
                divider(ui);
                ui.add_space(8.);
            }
            let (rect, r) = ui.allocate_exact_size(vec2(ui.available_width(), 46.), Sense::click());
            if r.clicked() {
                self.page = i;
            }
            let selected = i == self.page;
            if selected || r.hovered() {
                ui.painter()
                    .rect_filled(rect, 6., if selected { ACTIVE } else { LINE });
            }
            let c = if selected { GREEN } else { INK };
            glyph(icon, c, 19.).paint_at(
                ui,
                Rect::from_center_size(rect.left_center() + vec2(24., 0.), Vec2::splat(19.)),
            );
            ui.painter().text(
                rect.left_center() + vec2(47., 0.),
                Align2::LEFT_CENTER,
                *name,
                FontId::proportional(16.),
                c,
            );
            r.on_hover_cursor(CursorIcon::PointingHand);
        }
        ui.with_layout(Layout::bottom_up(Align::LEFT), |ui| {
            sub(
                ui,
                if on(&self.info["windows"]) {
                    "Windows  /  x64"
                } else {
                    "Linux  /  X11"
                },
            );
            ui.add(Label::new(RichText::new(text(&self.info["name"])).size(16.)).truncate());
            divider(ui);
        });
    }
    fn assist(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            title(ui, "共享本机");
            let active = on(&self.state["active"]);
            let status = if on(&self.state["waiting"]) {
                "等待网络"
            } else if !active {
                "未开启"
            } else if on(&self.state["paused"]) {
                "已暂停"
            } else if on(&self.state["connected"]) {
                "已连接"
            } else {
                "等待连接"
            };
            ui.label(
                RichText::new(status)
                    .size(14.)
                    .color(if active { GREEN } else { MUTED }),
            );
        });
        ui.add_space(6.);
        if on(&self.state["active"]) || on(&self.state["waiting"]) {
            self.live(ui);
        } else {
            ui.horizontal(|ui| {
                if ui
                    .selectable_label(!self.rtc && !self.lan, "Tailscale")
                    .clicked()
                {
                    self.lan = false;
                    self.rtc = false;
                }
                if ui.selectable_label(self.lan, "局域网直连").clicked() {
                    self.lan = true;
                    self.rtc = false;
                }
                if ui.selectable_label(self.rtc, "独立穿透").clicked() {
                    self.lan = false;
                    self.rtc = true;
                }
            });
            let width = ui.available_width();
            if self.rtc {
                ui.horizontal(|ui| {
                    let signal = text(&self.state["signal"]);
                    ui.add_sized(
                        [ui.available_width() - 138., 38.],
                        Label::new(if signal.is_empty() {
                            "未配置独立信令服务"
                        } else {
                            signal
                        })
                        .truncate(),
                    );
                    ui.checkbox(&mut self.relay, "强制中继");
                });
            } else if self.lan {
                ui.horizontal(|ui| {
                    for (v, h) in [
                        (&mut self.local, "本机 IPv4"),
                        (&mut self.addr, "对方 IPv4"),
                    ] {
                        ui.add_sized(
                            [(width - 12.) / 2., 42.],
                            TextEdit::singleline(v)
                                .hint_text(h)
                                .margin(Margin::symmetric(12, 10)),
                        );
                    }
                });
            } else {
                let label = if self.peer.is_empty() {
                    "选择受邀设备".to_string()
                } else {
                    format!(
                        "{}     {}",
                        text(&self.info["peers"][&self.peer]),
                        self.peer
                    )
                };
                ComboBox::from_id_salt("peer")
                    .width(width)
                    .height(215.)
                    .selected_text(label)
                    .truncate()
                    .show_ui(ui, |ui| {
                        if let Some(peers) = self.info["peers"].as_object() {
                            if peers.is_empty() {
                                sub(ui, "暂无在线设备");
                            }
                            for (ip, name) in peers {
                                ui.selectable_value(
                                    &mut self.peer,
                                    ip.clone(),
                                    format!("{}    {}", text(name), ip),
                                );
                            }
                        }
                    });
            }
            ui.horizontal(|ui| {
                let label = if self.full {
                    "完整桌面和应用窗口".into()
                } else if self.selected.is_empty() {
                    "选择共享窗口".into()
                } else {
                    format!("已选 {} 个目标", self.selected.len())
                };
                if ui
                    .add_sized(
                        [width - 190., 40.],
                        Button::image_and_text(glyph("AppWindow", MUTED, 18.), label),
                    )
                    .clicked()
                {
                    self.send(json!({"op":"targets"}));
                }
                ComboBox::from_id_salt("duration").width(180.).show_index(
                    ui,
                    &mut self.duration,
                    5,
                    |i| DURATIONS[i].0,
                );
            });
            ui.add_space(2.);
            ui.horizontal(|ui| {
                ui.checkbox(&mut self.control, "允许远程操作");
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if action(ui, "开始共享", "MonitorUp", true) {
                        if !self.full && self.selected.is_empty() {
                            self.note = "请先选择共享窗口".into();
                        } else if self.rtc && text(&self.state["signal"]).is_empty() {
                            self.note =
                                "请配置 WINDOWLINK_SIGNAL_URL 和 WINDOWLINK_SIGNAL_KEY".into();
                        } else if !self.rtc
                            && ((self.lan && (self.local.is_empty() || self.addr.is_empty()))
                                || (!self.lan && self.peer.is_empty()))
                        {
                            self.note = "请选择受邀设备或填写局域网地址".into();
                        } else {
                            self.dialog = "confirm".into();
                        }
                    }
                });
            });
        }
        ui.add_space(19.);
        divider(ui);
        ui.add_space(16.);
        ui.horizontal(|ui| {
            title(ui, "连接远程设备");
            if self.info["owned"].is_array() && ui.link("从我的设备发起远控").clicked() {
                self.page = 1;
            }
            if !self.invite.trim().is_empty() {
                sub(ui, invite_type(&self.invite));
            }
        });
        ui.add_space(4.);
        ui.horizontal(|ui| {
            let r = ui.add_sized(
                [ui.available_width() - 195., 44.],
                TextEdit::singleline(&mut self.invite)
                    .hint_text("粘贴邀请链接")
                    .id_salt("invite")
                    .char_limit(4096)
                    .password(true)
                    .margin(Margin::symmetric(12, 10)),
            );
            if std::mem::take(&mut self.focus_invite) {
                r.request_focus();
                r.scroll_to_me(None);
            }
            if ui
                .add_enabled_ui(!self.invite.is_empty(), |ui| tool(ui, "X", "清空邀请"))
                .inner
            {
                self.invite.clear();
                r.request_focus();
            }
            let ready = !self.invite.trim().is_empty();
            let submit = ui
                .add_enabled_ui(ready, |ui| action(ui, "连接", "ArrowUpRight", true))
                .inner;
            if ready && (submit || (r.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter)))) {
                self.send(json!({"op":"join","link":self.invite.trim()}));
                self.invite.clear();
                self.note = "正在打开远程会话".into();
            }
        });
    }
    fn live(&mut self, ui: &mut Ui) {
        let paused = on(&self.state["paused"]);
        let route = match text(&self.state["route"]) {
            "tail" => "Tailscale",
            "lan" => "局域网直连",
            "direct" => "ICE 直连",
            "relay" => "TURN 中继",
            _ => "等待协商",
        };
        ui.label(format!(
            "{}    /    {}    /    {}",
            text(&self.state["peer"]),
            route,
            if on(&self.state["control"]) {
                "允许远程操作"
            } else {
                "只读"
            }
        ));
        ui.horizontal(|ui| {
            if ui
                .add_enabled_ui(on(&self.state["ready"]), |ui| {
                    action(ui, "复制邀请", "Copy", true)
                })
                .inner
            {
                self.send(json!({"op":"copy"}));
            }
            if action(
                ui,
                if paused { "继续" } else { "暂停" },
                if paused { "Play" } else { "Pause" },
                false,
            ) {
                self.send(json!({"op":"pause"}));
            }
            if ui
                .add(Button::image_and_text(
                    glyph("CircleStop", RED, 18.),
                    RichText::new("结束共享").color(RED),
                ))
                .clicked()
            {
                self.send(json!({"op":"stop"}));
            }
        });
        if self.native.is_none() && on(&self.info["windows"]) {
            let mut protect = on(&self.state["protect"]);
            if ui.checkbox(&mut protect, "前台保护").changed() {
                self.send(json!({"op":"protect","enabled":protect}));
            }
        }
        ui.add_enabled_ui(on(&self.state["connected"]), |ui| {
            ui.horizontal(|ui| {
                let draft = ui.add_sized(
                    [ui.available_width() - 128., 38.],
                    TextEdit::singleline(&mut self.chat)
                        .hint_text("消息")
                        .char_limit(256),
                );
                sub(ui, &format!("{}/256", self.chat.chars().count()));
                let ready = !self.chat.trim().is_empty();
                let clicked = ui
                    .add_enabled_ui(ready, |ui| tool(ui, "Send", "发送消息"))
                    .inner;
                if ready
                    && (clicked || (draft.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter))))
                {
                    self.send(json!({"op":"chat","text":self.chat}));
                    self.chat.clear();
                    draft.request_focus();
                }
            });
        });
    }
}
const DURATIONS: [(&str, u32); 5] = [
    ("15 分钟", 15),
    ("30 分钟", 30),
    ("60 分钟", 60),
    ("120 分钟", 120),
    ("直到手动结束", 0),
];

impl Panel {
    fn device_rows(&self) -> Vec<(String, String)> {
        let group = match self.device_filter {
            1 => Some(&self.info["owned"]),
            2 => Some(&self.info["trusted"]),
            _ => None,
        };
        let mut rows = Vec::new();
        if let Some(peers) = self.info["peers"].as_object() {
            for (ip, value) in peers {
                let name = text(value);
                if !matches_words(&format!("{ip} {name}"), &self.query) {
                    continue;
                }
                if let Some(group) = group {
                    if !group
                        .as_array()
                        .is_some_and(|items| items.iter().any(|item| item == ip))
                    {
                        continue;
                    }
                }
                rows.push((ip.clone(), name.to_owned()));
            }
        }
        rows.sort_by_cached_key(|(ip, name)| {
            (
                !self.pinned.contains(ip),
                if self.sort_by_ip {
                    String::new()
                } else {
                    name.to_lowercase()
                },
                ip.parse::<std::net::Ipv4Addr>().ok(),
            )
        });
        rows
    }

    fn devices(&mut self, ui: &mut Ui) {
        title(ui, "我的设备");
        ui.add_space(6.);
        ui.horizontal(|ui| {
            ui.add(glyph("Search", MUTED, 18.));
            let field = ui.add_sized(
                [ui.available_width() - 54., 42.],
                TextEdit::singleline(&mut self.query)
                    .hint_text("搜索名称或地址")
                    .id_salt("device_search")
                    .margin(Margin::symmetric(12, 10)),
            );
            if std::mem::take(&mut self.focus_search) {
                field.request_focus();
                field.scroll_to_me(None);
            }
            if ui
                .add_enabled_ui(!self.query.is_empty(), |ui| tool(ui, "X", "清空搜索"))
                .inner
            {
                self.query.clear();
                field.request_focus();
            }
        });
        ui.horizontal(|ui| {
            ui.selectable_value(&mut self.device_filter, 0, "全部");
            if self.info["owned"].is_array() {
                ui.selectable_value(&mut self.device_filter, 1, "我的");
            }
            if self.info["trusted"].is_array() {
                ui.selectable_value(&mut self.device_filter, 2, "已信任");
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                ComboBox::from_id_salt("device_sort")
                    .selected_text(if self.sort_by_ip {
                        "地址升序"
                    } else {
                        "名称升序"
                    })
                    .show_ui(ui, |ui| {
                        ui.selectable_value(&mut self.sort_by_ip, false, "名称升序");
                        ui.selectable_value(&mut self.sort_by_ip, true, "地址升序");
                    });
            });
        });
        let rows = self.device_rows();
        if rows.is_empty() {
            sub(ui, "没有匹配的在线设备");
        } else {
            sub(ui, &format!("{} 台设备", rows.len()));
        }
        for (ip, name) in &rows {
            ui.push_id(ip, |ui| {
                ui.horizontal(|ui| {
                    let pinned = self.pinned.contains(ip);
                    if ui
                        .add(
                            Button::image(glyph(
                                if pinned { "Check" } else { "Plus" },
                                if pinned { GREEN } else { MUTED },
                                18.,
                            ))
                            .frame(false),
                        )
                        .on_hover_text(if pinned {
                            "取消置顶"
                        } else {
                            "本次置顶"
                        })
                        .clicked()
                    {
                        if pinned {
                            self.pinned.remove(ip);
                        } else {
                            self.pinned.insert(ip.clone());
                        }
                    }
                    ui.allocate_ui_with_layout(
                        vec2((ui.available_width() - 326.).max(126.), 52.),
                        Layout::top_down(Align::LEFT),
                        |ui| {
                            ui.spacing_mut().item_spacing.y = 2.;
                            ui.add(Label::new(name).truncate()).on_hover_text(name);
                            sub(ui, ip);
                        },
                    );
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        let owned = self.info["owned"]
                            .as_array()
                            .is_some_and(|v| v.iter().any(|i| i == ip));
                        let trusted = self.info["trusted"]
                            .as_array()
                            .is_some_and(|v| v.iter().any(|i| i == ip));
                        if owned
                            && ui
                                .add(Button::new(RichText::new("远程控制").color(BG)).fill(GREEN))
                                .clicked()
                        {
                            self.note = format!("正在连接 {name}");
                            self.send(json!({"op":"control","peer":ip}));
                        }
                        if owned
                            && ui
                                .add(
                                    Button::image(glyph(
                                        "ShieldCheck",
                                        if trusted { GREEN } else { MUTED },
                                        19.,
                                    ))
                                    .frame(false),
                                )
                                .on_hover_text(if trusted {
                                    "撤销免确认控制"
                                } else {
                                    "允许此设备控制本机"
                                })
                                .clicked()
                        {
                            self.peer = ip.clone();
                            self.dialog = if trusted { "untrust" } else { "trust" }.into();
                        }
                        if self.native.is_none() && tool(ui, "Unplug", "撤销配对") {
                            self.peer = ip.clone();
                            self.dialog = "revoke".into();
                        }
                        if tool(ui, "MonitorUp", "选择为受邀设备") {
                            self.peer = ip.clone();
                            self.lan = false;
                            self.rtc = false;
                            self.page = 0;
                        }
                        if tool(ui, "Copy", "复制设备地址") {
                            ui.ctx().copy_text(ip.clone());
                            self.note = "已复制设备地址".into();
                        }
                    });
                });
                divider(ui);
            });
        }
    }
    fn phone(&mut self, ui: &mut Ui) {
        title(ui, "手机投屏");
        ui.add_space(8.);
        let mirroring = self.mirroring || on(&self.state["mirror"]);
        ui.add_enabled_ui(!mirroring, |ui| {
            sub(ui, "已授权的 ADB 设备");
            ComboBox::from_id_salt("adb")
                .width(ui.available_width())
                .selected_text(if self.serial.is_empty() {
                    "选择设备"
                } else {
                    &self.serial
                })
                .truncate()
                .show_ui(ui, |ui| {
                    if let Some(devices) = self.info["devices"].as_array() {
                        for s in devices {
                            ui.selectable_value(&mut self.serial, text(s).into(), text(s));
                        }
                        if devices.is_empty() {
                            sub(ui, "未发现已授权设备");
                        }
                    }
                });
            ComboBox::from_id_salt("preset")
                .width(ui.available_width())
                .show_index(ui, &mut self.profile, 3, |i| {
                    [
                        "均衡    1280 / 30 fps",
                        "流畅    1920 / 60 fps",
                        "省流    800 / 20 fps",
                    ][i]
                });
            ui.horizontal(|ui| {
                ui.checkbox(&mut self.phone_control, "允许操作");
                ui.checkbox(&mut self.sound, "传输声音");
                ui.add_enabled(
                    self.phone_control,
                    Checkbox::new(&mut self.awake, "保持唤醒"),
                );
            });
        });
        ui.horizontal(|ui|{
            if mirroring{
                if action(ui,"结束投屏","CircleStop",false){self.send(json!({"op":"mirror_stop"}));}
            }else if action(ui,"开始投屏","Smartphone",true){
                self.send(json!({"op":"mirror","serial":self.serial,"quality":self.profile,"control":self.phone_control,"sound":self.sound,"awake":self.awake}));
            }
            if self.native.is_none()&&ui.add_enabled_ui(on(&self.state["ready"]),|ui|action(ui,"发送本机邀请","Send",false)).inner{
                self.send(json!({"op":"send","serial":self.serial}));
            }
        });
        ui.add_space(14.);
        divider(ui);
        sub(ui, "手机按键");
        ui.add_enabled_ui(mirroring && self.phone_control, |ui| {
            ui.horizontal_wrapped(|ui| {
                for (name, code) in [
                    ("返回", 4),
                    ("主页", 3),
                    ("最近任务", 187),
                    ("音量减", 25),
                    ("音量加", 24),
                ] {
                    if ui.button(name).clicked() {
                        self.send(json!({"op":"key","code":code,"serial":self.serial}));
                    }
                }
            });
        });
    }
    fn settings(&mut self, ui: &mut Ui) {
        title(ui, "共享设置");
        ui.add_space(8.);
        if self.native.is_some() {
            ui.checkbox(&mut self.restore, "恢复最小化的窗口");
            return;
        }
        ui.add_enabled_ui(!on(&self.state["active"]), |ui| {
            if on(&self.info["windows"]) {
                ui.checkbox(&mut self.restore, "恢复最小化的窗口");
                ui.checkbox(&mut self.remember, "允许 Tailscale 设备配对和重连");
                ui.checkbox(&mut self.protect, "前台保护");
                divider(ui);
                let folder = text(&self.state["folder"]);
                sub(
                    ui,
                    if folder.is_empty() {
                        "未共享文件目录"
                    } else {
                        folder
                    },
                );
                ui.horizontal(|ui| {
                    if action(ui, "选择目录", "FolderOpen", false) {
                        self.send(json!({"op":"folder","clear":false}));
                    }
                    if !folder.is_empty() && tool(ui, "X", "取消目录共享") {
                        self.send(json!({"op":"folder","clear":true}));
                    }
                });
            }
            ui.checkbox(&mut self.clip, "共享文本剪贴板");
        });
        if on(&self.info["windows"]) {
            divider(ui);
            if ui.link("兼容工具窗口").clicked() {
                self.send(json!({"op":"classic"}));
            }
        }
    }
    fn dialog(&mut self, ctx: &Context) {
        if self.dialog.is_empty() {
            return;
        }
        let result=Modal::new(Id::new("dialog")).show(ctx,|ui|{
            ui.set_width(484.);
            let pick=self.dialog=="pick";
            let revoke=self.dialog=="revoke";
            if self.dialog=="trust"||self.dialog=="untrust"{
                let grant=self.dialog=="trust";
                title(ui,if grant{"允许此设备控制本机？"}else{"撤销免确认控制？"});
                ui.label(format!("{}    {}",text(&self.info["peers"][&self.peer]),self.peer));
                ui.label(if grant{"个人共享开启期间，该设备可查看完整桌面和操作键鼠，无需再次确认。授权保留至撤销。"}else{"来自该设备的免确认会话将断开。"});
                ui.horizontal(|ui|{
                    if ui.button("取消").clicked(){self.dialog.clear();}
                    if ui.button(if grant{"允许此设备"}else{"撤销"}).clicked(){
                        self.send(json!({"op":"trust","peer":self.peer,"enabled":grant}));
                        self.dialog.clear();
                    }
                });
                return;
            }
            title(ui,if pick{"共享范围"}else if revoke{"撤销配对"}else{"确认共享"});
            if pick{
                if self.native.is_none()&&on(&self.info["windows"]){ui.checkbox(&mut self.full,"完整桌面和动态窗口列表（含新窗口）");}
                ui.add_enabled_ui(!self.full,|ui|{
                    ui.horizontal(|ui|{
                        ui.add(glyph("Search",MUTED,18.));
                        ui.add_sized([ui.available_width()-188.,36.],
                            TextEdit::singleline(&mut self.target_query).hint_text("按窗口标题搜索"));
                        if tool(ui,"X","清空窗口搜索"){self.target_query.clear();}
                        ui.toggle_value(&mut self.selected_only, format!("已选 {}",self.selected.len()))
                            .on_hover_text("仅查看已选窗口");
                    });
                    ScrollArea::vertical().max_height(328.).show(ui,|ui|{
                        let mut matches = 0;
                        for (id,label) in &self.targets{
                            let mut yes=self.selected.contains_key(id);
                            if (self.selected_only&&!yes)||!matches_words(label,&self.target_query){continue;}
                            matches+=1;
                            ui.push_id(id,|ui|{
                                if ui.add(Checkbox::new(&mut yes,label)).changed(){
                                    if yes{self.selected.insert(*id,label.clone());}else{self.selected.remove(id);}
                                }
                            });
                        }
                        if matches==0{sub(ui,"没有匹配的窗口");}
                    });
                });
            }else if revoke{
                ui.label(&self.peer);
            }else{
                let target=if self.rtc{"独立穿透"}else if self.lan{&self.addr}else{&self.peer};
                ui.label(format!("{}   /   {}   /   {}",target,if self.control{"允许操作"}else{"只读"},DURATIONS[self.duration].0));
                if self.rtc{ui.colored_label(RED,"持有邀请的人可以连接。结束共享后邀请失效。");}
                if self.full||self.selected.keys().any(|k|*k<0){
                    ui.colored_label(RED,"包括完整显示器和通知。允许操作时可使用全局键鼠。");
                }
                if self.full{ui.label("共享所有应用，包括新打开的窗口。");}
                else{ScrollArea::vertical().max_height(150.).show(ui,|ui|{for name in self.selected.values(){ui.label(name);}});}
                if self.clip{ui.label("共享文本剪贴板");}
                if self.remember&&!self.lan&&!self.rtc{ui.label("允许配对和重连");}
                if !self.rtc&&!text(&self.state["folder"]).is_empty(){ui.label(format!("共享目录：{}",text(&self.state["folder"])));}
            }
            divider(ui);
            ui.horizontal(|ui|{
                if ui.button("取消").clicked(){self.dialog.clear();}
                if action(ui,if pick{"确定"}else if revoke{"撤销"}else{"开始共享"},"Check",true){
                    if revoke{self.send(json!({"op":"revoke","peer":self.peer}));}
                    else if !pick{self.send(json!({"op":"start","targets":self.selected.keys().collect::<Vec<_>>(),"full":self.full,"control":self.control,
                        "peer":if self.lan{&self.addr}else{&self.peer},"local":self.local,"lan":self.lan,"rtc":self.rtc,"relay":self.relay,"restore":self.restore,
                        "minutes":DURATIONS[self.duration].1,"remember":self.remember,"protect":self.protect,"clip":self.clip}));}
                    self.dialog.clear();
                }
            });
        });
        if result.should_close() {
            self.dialog.clear();
        }
    }
}

impl eframe::App for Panel {
    fn update(&mut self, ctx: &Context, _: &mut eframe::Frame) {
        self.receive(ctx);
        if self.dialog.is_empty() {
            if ctx.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::F)) {
                self.page = 1;
                self.focus_search = true;
            }
            if ctx.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::L)) {
                self.page = 0;
                self.focus_invite = true;
            }
            if ctx.input_mut(|i| i.consume_key(Modifiers::NONE, Key::F5)) {
                self.send(json!({"op":"refresh"}));
            }
        }
        if self.native.is_some() {
            ctx.request_repaint_after(std::time::Duration::from_millis(180));
        }
        SidePanel::left("nav")
            .exact_width(202.)
            .resizable(false)
            .frame(
                Frame::new()
                    .inner_margin(16.)
                    .fill(Color32::from_rgb(31, 34, 39)),
            )
            .show(ctx, |ui| self.rail(ui));
        CentralPanel::default()
            .frame(
                Frame::new()
                    .inner_margin(Margin::symmetric(38, 18))
                    .fill(BG),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.add(glyph("Network", MUTED, 18.));
                    let ip = text(&self.info["local"]);
                    sub(
                        ui,
                        &format!("Tailscale    {}", if ip.is_empty() { "未连接" } else { ip }),
                    );
                    if !ip.is_empty() && tool(ui, "Copy", "复制本机地址") {
                        ctx.copy_text(ip.to_owned());
                        self.note = "已复制本机地址".into();
                    }
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if tool(ui, "RefreshCw", "刷新设备") {
                            self.send(json!({"op":"refresh"}));
                        }
                        sub(
                            ui,
                            &format!(
                                "{} 台在线",
                                self.info["peers"].as_object().map_or(0, |p| p.len())
                            ),
                        );
                    });
                });
                divider(ui);
                ui.add_space(11.);
                ScrollArea::vertical()
                    .id_salt(("panel", self.page))
                    .max_height(ui.available_height() - 54.)
                    .auto_shrink([false, false])
                    .show(ui, |ui| match self.page {
                        0 => self.assist(ui),
                        1 => self.devices(ui),
                        2 => self.phone(ui),
                        _ => self.settings(ui),
                    });
                divider(ui);
                ui.horizontal(|ui| {
                    ui.add(glyph("ShieldCheck", GREEN, 16.));
                    ui.add(
                        Label::new(
                            RichText::new(if self.note.is_empty() {
                                "就绪"
                            } else {
                                &self.note
                            })
                            .size(13.)
                            .color(MUTED),
                        )
                        .truncate(),
                    )
                    .on_hover_text(&self.note);
                });
            });
        self.dialog(ctx);
        if self.preview {
            self.frames += 1;
            ctx.request_repaint();
            if self.frames == 8 {
                ctx.send_viewport_cmd(ViewportCommand::Screenshot(Default::default()));
            }
            ctx.input(|i| {
                for event in &i.events {
                    if let Event::Screenshot { image, .. } = event {
                        let file = std::fs::File::create("target/console-preview.png").unwrap();
                        let mut enc =
                            png::Encoder::new(file, image.width() as u32, image.height() as u32);
                        enc.set_color(png::ColorType::Rgba);
                        let pixels: Vec<u8> =
                            image.pixels.iter().flat_map(|p| p.to_array()).collect();
                        enc.write_header()
                            .unwrap()
                            .write_image_data(&pixels)
                            .unwrap();
                    }
                }
            });
            if self.frames > 20 {
                ctx.send_viewport_cmd(ViewportCommand::Close);
            }
        }
    }
}

#[cfg(test)]
mod desktop_panel_tests {
    use super::*;

    fn panel() -> Panel {
        Panel {
            info: json!({
                "peers":{"100.64.0.11":"Alpha PC","100.64.0.3":"Beta 电脑","100.64.0.20":"Desk PC"},
                "owned":["100.64.0.3","100.64.0.20"],"trusted":["100.64.0.20"]
            }),
            ..Default::default()
        }
    }

    #[test]
    fn search_combines_words_and_filters() {
        let mut p = panel();
        p.query = "  pc   100.64  ".into();
        assert_eq!(p.device_rows().len(), 2);
        p.device_filter = 1;
        assert_eq!(
            p.device_rows(),
            vec![("100.64.0.20".to_string(), "Desk PC".to_string())]
        );
        p.query = "电脑 beta".into();
        assert_eq!(p.device_rows().len(), 1);
        p.device_filter = 2;
        assert!(p.device_rows().is_empty());
        assert!(matches_words("Editor   测试", "测 EDIT"));
    }

    #[test]
    fn numeric_sort_and_pin_do_not_grant_access() {
        let mut p = panel();
        let before = p.info.clone();
        assert_eq!(p.device_rows()[0].1, "Alpha PC");
        p.sort_by_ip = true;
        assert_eq!(p.device_rows()[0].0, "100.64.0.3");
        p.pinned.insert("100.64.0.11".to_string());
        assert_eq!(p.device_rows()[0].0, "100.64.0.11");
        assert_eq!(p.info, before);
    }

    #[test]
    fn invitation_label_never_contains_secrets() {
        for (input, label) in [
            (" wlrtc:private ", "独立穿透"),
            ("http://secret", "Tailscale"),
            ("https://secret", "局域网"),
            ("private", "未知格式"),
        ] {
            assert_eq!(invite_type(input), label);
        }
    }
}

fn main() -> eframe::Result {
    if std::env::args().any(|arg| arg == "--remote") {
        return remote::run();
    }
    let preview = std::env::args().any(|a| a == "--preview");
    #[cfg(not(windows))]
    if !preview && !std::env::args().any(|a| a == "--pipe") {
        return Ok(());
    }
    let opts = eframe::NativeOptions {
        viewport: ViewportBuilder::default()
            .with_inner_size([980., 668.])
            .with_min_inner_size([820., 605.])
            .with_active(!preview),
        ..Default::default()
    };
    eframe::run_native(
        "WindowLink",
        opts,
        Box::new(move |cc| Ok(Box::new(Panel::new(&cc.egui_ctx, preview)))),
    )
}
