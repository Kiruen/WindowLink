package io.windowlink.mobile;

import android.app.AlertDialog;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.widget.TextView;
import java.io.IOException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** One attended scrcpy session, accessible only over an already authorized adb transport. */
final class PhoneAssist {
    private final MainActivity app;
    private TextView status, toggle;
    private AlertDialog prompt;
    private volatile Session current;
    private String label = "未开启";

    PhoneAssist(MainActivity app) { this.app = app; }

    boolean running() { return current != null; }

    void attach(TextView status, TextView toggle) {
        this.status = status;
        this.toggle = toggle;
        update(label);
    }

    private void update(String text) {
        label = text;
        if (status != null) status.setText(text);
        if (toggle != null) {
            toggle.setText(current == null ? "接受电脑协助" : "结束协助");
            toggle.setTextColor(current == null ? 0xffb5d4ff : 0xffffa6a1);
            app.rounded(toggle, current == null ? 0xff23344a : 0xff482c2f);
        }
    }

    void toggle() {
        if (current != null) { stop(); return; }
        if (app.reconnecting || app.retryPending || app.socket != null) { app.toast("请先断开当前连接"); return; }
        Session session = new Session();
        current = session;
        countdown(session);
        new Thread(session, "WindowLink consent").start();
    }

    private void countdown(Session session) {
        if(current!=session||session.active)return;
        long left=session.deadline-android.os.SystemClock.elapsedRealtime();
        if(left<=0){stop();update("等待超时");return;}
        update("等待电脑 · "+SessionRules.duration(left));
        app.ui.postDelayed(()->countdown(session),Math.min(1000,left));
    }

    void stop() {
        Session previous = current;
        current = null;
        if (prompt != null) { prompt.dismiss(); prompt = null; }
        if (previous != null) previous.close();
        update("未开启");
    }

    private final class Session implements Runnable {
        final long deadline=android.os.SystemClock.elapsedRealtime()+120000;
        volatile LocalServerSocket server;
        volatile LocalSocket socket;
        volatile boolean allowed, active;
        final CountDownLatch decision = new CountDownLatch(1);

        void close() {
            decision.countDown();
            try { if (socket != null) socket.close(); } catch (IOException ignored) {}
            try { if (server != null) server.close(); } catch (IOException ignored) {}
        }

        void ask(int mode) {
            if (current != this || !app.hasWindowFocus()) { decision.countDown(); return; }
            String access = (mode & 1) != 0 ? "查看屏幕并操作手机" : "仅查看屏幕";
            if ((mode & 2) != 0) access += "，并传输声音";
            prompt = new AlertDialog.Builder(app).setTitle("允许本次电脑协助？")
                .setMessage("已授权的 ADB 电脑请求" + access + "。")
                .setPositiveButton("允许本次", (d, i) -> { allowed = true; decision.countDown(); })
                .setNegativeButton("拒绝", (d, i) -> decision.countDown())
                .setOnCancelListener(d -> decision.countDown()).show();
            prompt.getButton(AlertDialog.BUTTON_POSITIVE).setFilterTouchesWhenObscured(true);
        }

        @Override public void run() {
            try {
                server = new LocalServerSocket("io.windowlink.mobile.assist");
                if (current != this) return;
                socket = server.accept();
                if (current != this || socket.getPeerCredentials().getUid() != 2000) return;
                socket.setSoTimeout(5000);
                int mode = socket.getInputStream().read();
                if (mode < 0 || mode > 3) return;
                app.ui.post(() -> ask(mode));
                if (!decision.await(30, TimeUnit.SECONDS) || !allowed || current != this ||
                       android.os.SystemClock.elapsedRealtime()>=deadline) return;
                active = true;
                socket.getOutputStream().write(1);
                app.ui.post(() -> {
                    if (current == this) update((mode & 1) != 0 ? "正在协助 · 可操作" : "正在协助 · 只读");
                });
                socket.setSoTimeout(9000);
                while (current == this && socket.getInputStream().read() == 0)
                    socket.getOutputStream().write(0);
            } catch (IOException | InterruptedException ignored) {
                // Closing either end revokes this grant.
            } finally {
                close();
                app.ui.post(() -> { if (current == this) stop(); });
            }
        }
    }
}
