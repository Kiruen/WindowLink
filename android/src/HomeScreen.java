package io.windowlink.mobile;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.graphics.Typeface;
import android.text.InputFilter;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.*;
import java.net.URI;

import static io.windowlink.mobile.MainActivity.*;

final class HomeScreen {
    private final MainActivity app;
    private static final int BLUE = 0xffb5d4ff;
    private static final int BLUE_BG = 0xff23344a;
    private boolean devices;
    private String status = "未连接";
    private String draft = "";
    private EditText invite;

    HomeScreen(MainActivity app) { this.app = app; }

    void show(String nextStatus) {
        if (invite != null) draft = invite.getText().toString();
        invite = null;
        status = nextStatus;
        app.clear();
        app.library = true;
        app.header.setPadding(app.dp(16), 0, app.dp(8), 0);
        ImageView mark = new ImageView(app);
        mark.setImageResource(R.drawable.mark);
        app.add(app.header, mark, app.dp(31), app.dp(31), 0);
        TextView brand = app.text("WindowLink", 21, FG);
        brand.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        app.add(app.header, brand, 0, MATCH, 1);
        app.tool(app.header, R.drawable.settings, "连接设置", this::settings);

        ScrollView scroll = new ScrollView(app);
        scroll.setFillViewport(true);
        LinearLayout content = app.row(true);
        content.setGravity(Gravity.TOP);
        content.setPadding(app.dp(18), app.dp(16), app.dp(18), app.dp(20));
        content.setFocusableInTouchMode(true);
        scroll.addView(content);
        app.add(app.body, scroll, MATCH, 0, 1);
        if (!devices) {
            heading(content, "共享本机", "ADB");
            TextView mode = app.text("", 13, MUTED);
            mode.setSingleLine(false);
            mode.setMaxLines(2);
            mode.setPadding(0, 0, app.dp(6), 0);
            TextView toggle = app.tab("接受电脑协助", false, app.phoneAssist::toggle);
            toggle.setMinWidth(app.dp(120));
            app.rounded(toggle, BLUE_BG);
            LinearLayout actions = app.row(false);
            app.add(actions, mode, 0, MATCH, 1);
            app.add(actions, toggle, WRAP, MATCH, 0);
            app.phoneAssist.attach(mode, toggle);
            app.add(content, actions, MATCH, app.dp(46), 0);
            app.add(content, new View(app), MATCH, app.dp(15), 0);
            connection(content);
        }
        paired(content);
        content.requestFocus();

        LinearLayout nav = app.row(false);
        nav.setBackgroundColor(CARD);
        app.add(app.root, nav, MATCH, app.dp(62), 0);
        destination(nav, R.drawable.link, "连接", false);
        destination(nav, R.drawable.screen, "设备", true);
    }

    private void destination(LinearLayout nav, int icon, String title, boolean devicePage) {
        boolean selected = devices == devicePage;
        LinearLayout item = app.row(true);
        item.setGravity(Gravity.CENTER);
        ImageView image = new ImageView(app);
        image.setImageResource(icon);
        image.setColorFilter(selected ? BLUE : MUTED);
        app.add(item, image, app.dp(21), app.dp(21), 0);
        TextView label = app.text(title, 12, selected ? BLUE : MUTED);
        label.setGravity(Gravity.CENTER);
        app.add(item, label, MATCH, app.dp(25), 0);
        item.setContentDescription(title);
        item.setSelected(selected);
        item.setOnClickListener(v -> { devices = devicePage; show(status); });
        app.add(nav, item, 0, MATCH, 1);
    }

    private void heading(LinearLayout content, String label, String detail) {
        LinearLayout row = app.row(false);
        TextView title = app.text(label, 19, FG);
        title.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        title.setPadding(0, 0, app.dp(10), 0);
        app.add(row, title, 0, MATCH, 1);
        if (!detail.isEmpty()) app.add(row, app.text(detail, 12, MUTED), WRAP, MATCH, 0);
        app.add(content, row, MATCH, app.dp(50), 0);
    }

    private void connection(LinearLayout content) {
        heading(content, "连接远程设备", "");
        TextView connectionStatus = app.text(status, 13, MUTED);
        connectionStatus.setSingleLine(false);
        connectionStatus.setPadding(0, 0, 0, app.dp(6));
        app.add(content, connectionStatus, MATCH, WRAP, 0);
        if(app.reconnecting){
            app.add(content,app.tab("停止重连",false,()->{
                app.disconnect();
                app.home("已断开");
            }),MATCH,app.dp(42),0);
        }
        TextView label = app.text("邀请链接", 13, MUTED);
        label.setPadding(0, 0, 0, 0);
        app.add(content, label, MATCH, app.dp(31), 0);

        LinearLayout field = app.row(false);
        app.rounded(field, CARD);
        ImageView link = new ImageView(app);
        link.setImageResource(R.drawable.link);
        link.setColorFilter(MUTED);
        app.add(field, link, app.dp(38), app.dp(19), 0);
        invite = new EditText(app);
        invite.setTextSize(15);
        invite.setSingleLine(true);
        invite.setHint("粘贴邀请链接");
        invite.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        invite.setImeOptions(EditorInfo.IME_ACTION_GO | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        invite.setBackgroundColor(android.graphics.Color.TRANSPARENT);
        invite.setPadding(0, 0, 0, 0);
        invite.setText(draft);
        invite.setOnEditorActionListener((v, action, event) -> {
            if (action != EditorInfo.IME_ACTION_GO) return false;
            connect();
            return true;
        });
        app.add(field, invite, 0, MATCH, 1);
        app.tool(field, R.drawable.paste, "粘贴邀请链接", this::paste);
        app.add(content, field, MATCH, app.dp(51), 0);
        app.add(content, new View(app), MATCH, app.dp(10), 0);

        TextView connect = app.tab("建立连接", true, this::connect);
        app.rounded(connect, BLUE);
        connect.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        app.add(content, connect, MATCH, app.dp(46), 0);
        app.add(content, new View(app), MATCH, app.dp(14), 0);
    }

    private void connect() {
        String value = invite.getText().toString().trim();
        if (value.isEmpty()) {
            String saved=Pairing.load(app.prefs);
            if(saved.isEmpty())app.toast("请输入电脑上的邀请链接");
            else app.accept(saved);
            return;
        }
        invite.setText("");
        draft = "";
        app.getSystemService(android.view.inputmethod.InputMethodManager.class)
            .hideSoftInputFromWindow(invite.getWindowToken(), 0);
        app.accept(value);
    }

    private void paste() {
        ClipData clipboard = app.getSystemService(ClipboardManager.class).getPrimaryClip();
        if (clipboard == null || clipboard.getItemCount() == 0) { app.toast("剪贴板为空"); return; }
        CharSequence value = clipboard.getItemAt(0).getText();
        if (value == null) { app.toast("剪贴板没有文本链接"); return; }
        invite.setText(value.toString().trim());
        invite.setSelection(invite.length());
    }

    private void paired(LinearLayout content) {
        java.util.List<String> savedDevices = Pairing.list(app.prefs);
        heading(content, "已配对设备", "");
        if (savedDevices.isEmpty()) {
            app.add(content, app.text("暂无配对设备", 14, MUTED), MATCH, app.dp(49), 0);
            if (devices) app.add(content, app.tab("连接新设备", true, () -> {
                devices = false;
                show(status);
            }), MATCH, app.dp(46), 0);
            return;
        }
        for (String saved:savedDevices) {
            pairedDevice(content,saved);
            app.add(content,new View(app),MATCH,app.dp(8),0);
        }
    }

    private void pairedDevice(LinearLayout content,String saved) {
        String address = URI.create(saved).getHost();
        String name = Pairing.name(app.prefs,address);
        LinearLayout pc = app.row(false);
        pc.setPadding(app.dp(10), 0, app.dp(4), 0);
        app.rounded(pc, CARD);
        ImageView image = new ImageView(app);
        image.setImageResource(R.drawable.screen);
        image.setColorFilter(BLUE);
        app.rounded(image, BLUE_BG);
        int pad = app.dp(9);
        image.setPadding(pad, pad, pad, pad);
        app.add(pc, image, app.dp(40), app.dp(40), 0);

        LinearLayout words = app.row(true);
        app.add(words, app.text(name, 16, FG), MATCH, app.dp(27), 0);
        app.add(words, app.text(address + "  ·  Tailscale", 12, MUTED), MATCH, app.dp(21), 0);
        app.add(pc, words, 0, WRAP, 1);
        pc.setOnClickListener(v -> app.accept(saved));
        app.tool(pc, R.drawable.connect_device, "连接电脑", () -> app.accept(saved));
        app.tool(pc, R.drawable.menu, "设备选项", () -> new AlertDialog.Builder(app)
            .setTitle(name).setItems(new String[]{"连接电脑", "重命名", "忘记设备"}, (d, i) -> {
                if (i == 0) app.accept(saved);
                else if (i == 1) rename(address, name);
                else forget(address);
            }).show());
        app.add(content, pc, MATCH, app.dp(70), 0);
    }

    private void rename(String address, String name) {
        EditText field = new EditText(app);
        field.setSingleLine();
        field.setFilters(new InputFilter[]{new InputFilter.LengthFilter(40)});
        field.setText(name);
        field.selectAll();
        new AlertDialog.Builder(app).setTitle("设备名称").setView(field)
            .setNegativeButton("取消", null).setPositiveButton("保存", (d, i) -> {
                String value = field.getText().toString().trim();
                if (value.isEmpty()) app.prefs.edit().remove("device.name." + address).apply();
                else app.prefs.edit().putString("device.name." + address, value).apply();
                show(status);
            }).show();
    }

    private void forget(String address) {
        new AlertDialog.Builder(app).setTitle("忘记配对设备？")
            .setNegativeButton("取消", null).setPositiveButton("忘记", (d, i) -> {
                app.disconnect();
                Pairing.forget(app.prefs,address);
                show("未连接");
            }).show();
    }

    private void settings() {
        String[] choices = {app.prefs.getBoolean("auto.reconnect", true) ? "关闭启动时自动连接" : "开启启动时自动连接",
            app.prefs.getBoolean("library.previews", true) ? "默认隐藏窗口预览" : "默认显示窗口预览"};
        new AlertDialog.Builder(app).setTitle("连接设置").setItems(choices, (dialog, index) -> {
            String key = index == 0 ? "auto.reconnect" : "library.previews";
            app.prefs.edit().putBoolean(key, !app.prefs.getBoolean(key, true)).apply();
            settings();
        }).setNegativeButton("完成", null).show();
    }
}
