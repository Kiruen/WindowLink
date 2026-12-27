package io.windowlink.mobile;

import android.media.MediaCodec;
import android.media.MediaFormat;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.view.Surface;
import java.nio.ByteBuffer;
import java.util.ArrayDeque;
import okhttp3.*;
import okio.ByteString;
import org.json.JSONObject;

final class AvcPlayer extends WebSocketListener {
    private final HandlerThread thread = new HandlerThread("WindowLink AVC");
    private final Handler worker;
    private final Handler ui;
    private final Surface output;
    private final Runnable failed;
    private final ArrayDeque<byte[]> frames = new ArrayDeque<>();
    private MediaCodec decoder;
    private WebSocket socket;
    private volatile boolean closed;
    volatile String codecName = "";
    volatile String encoder = "", capture = "";
    volatile int width, height;
    volatile long rendered, receivedBytes, skipped;
    private int nalLength;
    private int fps=30;
    private long presentationUs;

    AvcPlayer(OkHttpClient client, Request request, Handler ui, Surface output, Runnable failed) {
        this.ui = ui;
        this.output = output;
        this.failed = failed;
        thread.start();
        worker = new Handler(thread.getLooper());
        socket = client.newWebSocket(request, this);
        worker.postDelayed(startup, 6500);
    }

    private final Runnable startup = () -> { if (rendered == 0) fail(); };

    @Override public void onMessage(WebSocket ws, String message) {
        worker.post(() -> {
            try {
                JSONObject config = new JSONObject(message);
                width = config.getInt("width");
                height = config.getInt("height");
                fps = Math.max(1,config.optInt("fps",30));
                encoder = config.optString("encoder");
                capture = config.optString("capture");
                if (width < 2 || height < 2 || width > 1920 || height > 1920) fail();
            } catch (Exception error) { android.util.Log.w("WindowLinkAVC","Video metadata",error);fail(); }
        });
    }

    @Override public void onMessage(WebSocket ws, ByteString packet) {
        worker.post(() -> {
            if (closed) return;
            try {
                byte[] data = packet.toByteArray();
                if (data.length < 2) throw new IllegalArgumentException();
                if (data[0] == 0) configure(data);
                else if ((data[0] == 1 || data[0] == 2) && decoder != null && frames.size() < 4) {
                    receivedBytes += data.length;
                    frames.addLast(data);
                } else throw new IllegalArgumentException();
            } catch (Exception error) { android.util.Log.w("WindowLinkAVC","Video setup",error);fail(); }
        });
    }

    private static int unsignedShort(ByteBuffer in) { return in.getShort() & 0xffff; }

    private static ByteBuffer parameterSets(ByteBuffer in, int count) {
        ByteBuffer out = ByteBuffer.allocate(in.remaining() * 2);
        for (int i = 0; i < count; i++) {
            byte[] nal = new byte[unsignedShort(in)];
            in.get(nal);
            out.putInt(1).put(nal);
        }
        out.flip();
        return out;
    }

    private void configure(byte[] data) throws Exception {
        if (decoder != null || width == 0) throw new IllegalArgumentException();
        ByteBuffer config = ByteBuffer.wrap(data, 5, data.length - 5);
        nalLength = (config.get() & 3) + 1;
        ByteBuffer sps = parameterSets(config, config.get() & 31);
        ByteBuffer pps = parameterSets(config, config.get() & 255);
        MediaFormat format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height);
        format.setByteBuffer("csd-0", sps);
        format.setByteBuffer("csd-1", pps);
        if (Build.VERSION.SDK_INT >= 30) format.setInteger(MediaFormat.KEY_LOW_LATENCY, 1);
        decoder = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
        decoder.configure(format, output, null, 0);
        decoder.start();
        codecName = decoder.getName();
        android.util.Log.i("WindowLinkAVC",codecName);
        worker.post(this::pump);
    }

    private void pump() {
        if (closed || decoder == null) return;
        try {
            while (!frames.isEmpty()) {
                int index = decoder.dequeueInputBuffer(0);
                if (index < 0) break;
                ByteBuffer input = decoder.getInputBuffer(index);
                input.clear();
                byte[] packet = frames.removeFirst();
                int offset = 1;
                while (offset < packet.length) {
                    int length = 0;
                    for (int i = 0; i < nalLength; i++) length = (length << 8) | (packet[offset++] & 255);
                    if (length <= 0 || length > packet.length - offset) throw new IllegalArgumentException();
                    // MediaCodec may return a native-order buffer. Annex B has a fixed byte order.
                    input.put((byte)0).put((byte)0).put((byte)0).put((byte)1);
                    input.put(packet, offset, length);
                    offset += length;
                }
                presentationUs += 1000000L/fps;
                decoder.queueInputBuffer(index, 0, input.position(), presentationUs,
                    packet[0] == 2 ? MediaCodec.BUFFER_FLAG_KEY_FRAME : 0);
                if (!socket.send("ack")) { fail(); return; }
            }
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            // Decode every reference, but never present a burst of stale frames
            // in the same display interval after network or decoder congestion.
            int index = decoder.dequeueOutputBuffer(info, 0);
            if (index >= 0) {
                int newer;
                while ((newer = decoder.dequeueOutputBuffer(info, 0)) >= 0) {
                    decoder.releaseOutputBuffer(index, false);
                    skipped++;
                    index = newer;
                }
                decoder.releaseOutputBuffer(index, true);
                rendered++;
                if(rendered==1){
                    android.util.Log.i("WindowLinkAVC","First decoded frame");
                }
            }
            worker.postDelayed(this::pump, 4);
        } catch (Exception error) { android.util.Log.w("WindowLinkAVC","Video decode",error);fail(); }
    }

    @Override public void onFailure(WebSocket ws, Throwable error, Response response) {
        if(!closed)android.util.Log.w("WindowLinkAVC","Media socket: "+(response==null?error.getClass().getSimpleName():response.code()));
        fail();
    }
    @Override public void onClosed(WebSocket ws, int code, String reason) { fail(); }
    @Override public void onClosing(WebSocket ws, int code, String reason) {
        ws.close(1000, null);
        fail();
    }

    private void fail() {
        ui.post(() -> { if (!closed) failed.run(); });
    }

    void close() {
        if (closed) return;
        closed = true;
        socket.cancel();
        worker.post(() -> {
            try {
                if (decoder != null) decoder.release();
            } finally {
                output.release();
                thread.quitSafely();
            }
        });
    }
}
