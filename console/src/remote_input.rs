//! Translate raw egui events in order, including multiple clicks in one frame.
use eframe::egui::{self, Event, ImeEvent, Key, Modifiers, PointerButton, Pos2, Rect};
use serde_json::{json, Value};

type Pixel = [u32; 2];

#[derive(Default)]
pub struct RemoteInput {
    pointer: Option<Pos2>,
    pressed: Option<(Pos2, Pixel, PointerButton)>,
    dragging: Option<Pixel>,
    composing: bool,
    local_focus: bool,
}

fn pixel(image: Rect, visible: Rect, size: Pixel, pos: Pos2) -> Option<Pixel> {
    if !image.is_positive()
        || !visible.is_positive()
        || !visible.contains(pos)
        || !image.is_finite()
        || size.contains(&0)
    {
        return None;
    }
    // Clip the hit test, not the denominator of the coordinate conversion.
    let axis = |d: f32, width: f32, n: u32| ((d / width * n as f32) as u32).min(n - 1);
    Some([
        axis(pos.x - image.min.x, image.width(), size[0]),
        axis(pos.y - image.min.y, image.height(), size[1]),
    ])
}

fn mouse(op: &str, [x, y]: Pixel) -> Value {
    json!({"op":op,"x":x,"y":y})
}

fn key_message(key: Key, mods: Modifiers) -> Option<Value> {
    if mods.alt || mods.shift && (mods.ctrl || mods.command) {
        return None;
    }
    if mods.ctrl || mods.command {
        let name = match key {
            Key::A => "a",
            Key::C => "c",
            Key::V => "v",
            Key::X => "x",
            Key::Z => "z",
            Key::S => "s",
            Key::F => "f",
            Key::Y => "y",
            _ => return None,
        };
        return Some(json!({"op":"shortcut","key":name}));
    }
    let vk = match key {
        Key::PageUp => 33,
        Key::PageDown => 34,
        Key::End => 35,
        Key::Home => 36,
        Key::ArrowLeft => 37,
        Key::ArrowUp => 38,
        Key::ArrowRight => 39,
        Key::ArrowDown => 40,
        Key::Delete => 46,
        Key::Tab => 9,
        Key::Escape => 27,
        // A single-window host accepts these two controls via its text path.
        Key::Backspace => return Some(json!({"op":"text","text":"\u{8}"})),
        Key::Enter => return Some(json!({"op":"text","text":"\r"})),
        _ => return None,
    };
    Some(json!({"op":"key","key":vk}))
}

impl RemoteInput {
    fn cancel(&mut self, out: &mut Vec<Value>) {
        if let Some(last) = self.dragging.take() {
            out.push(mouse("up", last));
        }
        self.pressed = None;
        self.composing = false;
    }

    fn handle(&mut self, event: &Event, hit: Option<Pixel>, out: &mut Vec<Value>) {
        let Some(point) = hit else {
            self.cancel(out);
            return;
        };
        match event {
            Event::PointerButton {
                pos,
                button,
                pressed: true,
                ..
            } if self.pressed.is_none()
                && matches!(button, PointerButton::Primary | PointerButton::Secondary) =>
            {
                self.pressed = Some((*pos, point, *button));
            }
            Event::PointerButton {
                button,
                pressed: false,
                ..
            } => {
                if let Some((_, _, pressed)) = self.pressed {
                    if *button != pressed {
                        return;
                    }
                    let op = if self.dragging.take().is_some() {
                        "up"
                    } else if pressed == PointerButton::Secondary {
                        "right"
                    } else {
                        "tap"
                    };
                    out.push(mouse(op, point));
                    self.pressed = None;
                }
            }
            Event::PointerMoved(pos) => {
                if let Some((origin, start, button)) = self.pressed {
                    if self.dragging.is_none() && pos.distance(origin) >= 3. {
                        if button != PointerButton::Primary {
                            self.pressed = None;
                            return;
                        }
                        out.push(mouse("down", start));
                        self.dragging = Some(start);
                    }
                    if self.dragging.is_none() || self.dragging == Some(point) {
                        return;
                    }
                    self.dragging = Some(point);
                }
                // The last move before each non-move event is sufficient.
                if out.last().is_some_and(|v| v["op"] == "move") {
                    out.pop();
                }
                out.push(mouse("move", point));
            }
            Event::MouseWheel {
                delta, modifiers, ..
            } if delta.y != 0. && !modifiers.command && !modifiers.ctrl => {
                let mut msg = mouse("scroll", point);
                msg["dy"] = json!(if delta.y > 0. { 1 } else { -1 });
                out.push(msg);
            }
            Event::Ime(ImeEvent::Preedit(s)) => self.composing = !s.is_empty(),
            Event::Ime(ImeEvent::Disabled) => self.composing = false,
            Event::Ime(ImeEvent::Commit(text)) | Event::Text(text)
                if !self.composing || matches!(event, Event::Ime(_)) =>
            {
                self.composing = false;
                let mut chars = text.chars();
                loop {
                    let part: String = chars.by_ref().take(512).collect();
                    if part.is_empty() {
                        break;
                    }
                    out.push(json!({"op":"text","text":part}));
                }
            }
            Event::Key {
                key,
                pressed: true,
                modifiers,
                repeat,
                ..
            } if !self.composing => {
                if *repeat && (modifiers.ctrl || modifiers.command) {
                    return;
                }
                out.extend(key_message(*key, *modifiers));
            }
            // winit represents Ctrl+C/X/V as dedicated events. Never forward
            // the local clipboard payload; request the remote shortcut only.
            Event::Copy | Event::Cut | Event::Paste(_) if !self.composing => {
                let key = match event {
                    Event::Copy => "c",
                    Event::Cut => "x",
                    _ => "v",
                };
                out.push(json!({"op":"shortcut","key":key}));
            }
            _ => {}
        }
    }

    pub fn events(
        &mut self,
        ui: &mut egui::Ui,
        image: Rect,
        size: [u32; 2],
        enabled: bool,
    ) -> Vec<Value> {
        let mut out = Vec::new();
        let visible = ui.clip_rect().intersect(image);
        let local_focus = ui.ctx().wants_keyboard_input() || ui.memory(|m| m.any_popup_open());
        let had_local_focus = std::mem::replace(&mut self.local_focus, local_focus);
        let focused = ui.input(|i| i.focused);
        if !enabled
            || !ui.is_enabled()
            || !focused
            || local_focus
            || size.contains(&0)
            || !visible.is_positive()
        {
            self.cancel(&mut out);
            self.pointer = None;
            return out;
        }
        let hit = |pos: Pos2| {
            let p = pixel(image, visible, size, pos)?;
            (ui.ctx().layer_id_at(pos) == Some(ui.layer_id())).then_some(p)
        };
        let hover = ui.input(|i| i.pointer.hover_pos());
        let events = ui.input(|i| i.events.clone());
        if self.pointer.is_none() {
            self.pointer = hover;
        }
        for event in &events {
            match event {
                Event::WindowFocused(false) => {
                    self.cancel(&mut out);
                    self.pointer = None;
                    return out;
                }
                Event::PointerMoved(pos) | Event::PointerButton { pos, .. } => {
                    self.pointer = Some(*pos)
                }
                Event::PointerGone => self.pointer = None,
                _ if had_local_focus => continue,
                _ => {}
            }
            self.handle(event, self.pointer.and_then(hit), &mut out);
        }
        self.pointer = hover;
        if let Some(pos) = hover.filter(|p| hit(*p).is_some()) {
            ui.output_mut(|o| {
                o.ime = Some(egui::output::IMEOutput {
                    rect: visible,
                    cursor_rect: Rect::from_min_size(pos, egui::vec2(1., 16.)),
                })
            });
        } else {
            self.cancel(&mut out);
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use egui::pos2;

    fn button(pressed: bool) -> Event {
        Event::PointerButton {
            pos: pos2(1., 1.),
            button: PointerButton::Primary,
            pressed,
            modifiers: Modifiers::NONE,
        }
    }

    #[test]
    fn clipping_keeps_original_coordinates() {
        let image = Rect::from_min_max(pos2(-50., 0.), pos2(50., 100.));
        let visible = Rect::from_min_max(pos2(0., 20.), pos2(50., 100.));
        assert_eq!(
            pixel(image, visible, [1000, 500], pos2(0., 20.)),
            Some([500, 100])
        );
        assert_eq!(pixel(image, visible, [1000, 500], pos2(-1., 20.)), None);
        assert_eq!(
            pixel(image, visible, [1000, 500], pos2(50., 100.)),
            Some([999, 499])
        );
    }

    #[test]
    fn double_click_and_drag_exit() {
        let mut input = RemoteInput::default();
        let mut out = vec![];
        for down in [true, false, true, false, true] {
            input.handle(&button(down), Some([10, 10]), &mut out);
        }
        input.handle(&Event::PointerMoved(pos2(5., 5.)), Some([50, 50]), &mut out);
        input.handle(&Event::PointerGone, None, &mut out);
        input.handle(&button(false), Some([10, 10]), &mut out);
        assert_eq!(
            out,
            vec![
                mouse("tap", [10, 10]),
                mouse("tap", [10, 10]),
                mouse("down", [10, 10]),
                mouse("move", [50, 50]),
                mouse("up", [50, 50])
            ]
        );
    }

    #[test]
    fn local_edit_focus_releases_once_and_blocks_typing() {
        let mut input = RemoteInput {
            dragging: Some([18, 24]),
            ..Default::default()
        };
        let ctx = egui::Context::default();
        let mut out = vec![];
        let raw = egui::RawInput {
            events: vec![
                Event::PointerMoved(pos2(30., 30.)),
                Event::Text("local".into()),
            ],
            focused: true,
            ..Default::default()
        };
        let _ = ctx.run(raw, |ctx| {
            egui::CentralPanel::default().show(ctx, |ui| {
                ui.text_edit_singleline(&mut String::new()).request_focus();
                let image = ui.clip_rect();
                out.extend(input.events(ui, image, [100, 100], true));
                out.extend(input.events(ui, image, [100, 100], true));
            });
        });
        assert_eq!(out, vec![mouse("up", [18, 24])]);
    }

    #[test]
    fn committed_text_only_and_no_local_clipboard() {
        let mut input = RemoteInput::default();
        let mut out = vec![];
        for event in [
            Event::Ime(ImeEvent::Preedit("zhong".into())),
            Event::Ime(ImeEvent::Commit("中".into())),
            Event::Paste("private".into()),
            Event::Text("文".repeat(513)),
        ] {
            input.handle(&event, Some([0, 0]), &mut out);
        }
        assert_eq!(out[0], json!({"op":"text","text":"中"}));
        assert_eq!(out[1], json!({"op":"shortcut","key":"v"}));
        assert_eq!(out[2]["text"].as_str().unwrap().chars().count(), 512);
        assert_eq!(out[3]["text"], "文");
        assert_eq!(
            key_message(Key::ArrowLeft, Modifiers::NONE).unwrap()["key"],
            37
        );
        assert!(key_message(Key::Q, Modifiers::CTRL).is_none());
    }
}
