package io.windowlink.mobile;

import android.content.res.AssetManager;
import android.net.Uri;
import android.os.Build;
import android.util.JsonReader;
import android.util.JsonToken;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ConsoleMessage;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.StringReader;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.HashMap;
import java.util.Map;

/** A packaged WebRTC controller. Only the authenticated signaling connection leaves the local origin. */
final class RtcViewer extends WebView {
    static final String PREFIX = "wlrtc:";
    private static final String DOMAIN = "appassets.androidplatform.net";
    private static final String PAGE = "https://" + DOMAIN + "/index.html";
    private final MainActivity app;
    private Runnable unregisterBack;

    static URI signalOrigin(String link) throws IOException {
        if (!link.startsWith(PREFIX) || link.length() > 2048) throw new IllegalArgumentException();
        String encoded = link.substring(PREFIX.length());
        if (!encoded.matches("[A-Za-z0-9_-]+")) throw new IllegalArgumentException();
        byte[] bytes = Base64.getUrlDecoder().decode(encoded);
        String json = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString();
        Map<String,String> fields = new HashMap<>();
        try (JsonReader reader = new JsonReader(new StringReader(json))) {
            reader.beginObject();
            while (reader.hasNext()) {
                String name = reader.nextName();
                if (fields.containsKey(name)) throw new IllegalArgumentException();
                if (name.equals("relay") && reader.peek() == JsonToken.BOOLEAN)
                    fields.put(name, Boolean.toString(reader.nextBoolean()));
                else if ((name.equals("url") || name.equals("room") || name.equals("token"))
                        && reader.peek() == JsonToken.STRING)
                    fields.put(name, reader.nextString());
                else throw new IllegalArgumentException();
            }
            reader.endObject();
            if (reader.peek() != JsonToken.END_DOCUMENT || fields.size() != 4
                    || !fields.get("room").matches("[a-f0-9]{32}")
                    || !fields.get("token").matches("[A-Za-z0-9_-]{32}"))
                throw new IllegalArgumentException();
        }
        URI origin = URI.create(fields.get("url"));
        String host = origin.getHost();
        int port = origin.getPort();
        if (host == null || !host.matches("[a-zA-Z0-9.-]+|\\[[a-fA-F0-9:.]+\\]")
                || port == 0 || port > 65535
                || !origin.toString().equals("wss://" + host + (port < 0 ? "" : ":" + port)))
            throw new IllegalArgumentException();
        return origin;
    }

    RtcViewer(MainActivity app, URI signal) {
        super(app);
        this.app = app;
        setBackgroundColor(MainActivity.BG);
        setSaveEnabled(false);
        setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings settings = getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setGeolocationEnabled(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptEnabled(true);
        setWebChromeClient(new WebChromeClient() {
            @Override public boolean onConsoleMessage(ConsoleMessage msg) { return true; }
        });
        setWebViewClient(new LocalClient(app.getAssets(), signal));
        if (Build.VERSION.SDK_INT >= 33) unregisterBack = Back.register(app);
    }

    private static final class Back {
        static Runnable register(MainActivity app) {
            android.window.OnBackInvokedCallback callback = app::closeRtc;
            android.window.OnBackInvokedDispatcher dispatcher = app.getOnBackInvokedDispatcher();
            dispatcher.registerOnBackInvokedCallback(android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
            return () -> dispatcher.unregisterOnBackInvokedCallback(callback);
        }
    }

    void start(String link) { loadUrl(PAGE + "#" + link); }

    void release() {
        if (unregisterBack != null) unregisterBack.run();
        if (getParent() instanceof ViewGroup) ((ViewGroup) getParent()).removeView(this);
        destroy();
    }

    private final class LocalClient extends WebViewClient {
        private final AssetManager assets;
        private final Map<String,String> headers = new HashMap<>();

        LocalClient(AssetManager assets, URI signal) {
            this.assets = assets;
            headers.put("Cache-Control", "no-store");
            headers.put("Referrer-Policy", "no-referrer");
            headers.put("X-Content-Type-Options", "nosniff");
            headers.put("Content-Security-Policy", "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                + "form-action 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                + "img-src 'self' blob: data:; connect-src " + signal);
        }

        @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return true;
        }

        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            if ("GET".equals(request.getMethod()) && "https".equals(uri.getScheme())
                    && DOMAIN.equals(uri.getEncodedAuthority()) && uri.getEncodedQuery() == null) {
                String path = uri.getEncodedPath();
                if (path != null && path.matches("/(index[.]html|(app|manager)[.]css|(icons|app|rtc|manager)[.]js)")
                        && request.isForMainFrame() == path.equals("/index.html")) {
                    String mime = path.endsWith(".html") ? "text/html" :
                        path.endsWith(".css") ? "text/css" : "text/javascript";
                    try {
                        return new WebResourceResponse(mime, "UTF-8", 200, "OK", headers, assets.open("rtc" + path));
                    } catch (IOException ignored) { /* Never fall back to the network. */ }
                }
            }
            return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden", headers,
                new ByteArrayInputStream(new byte[0]));
        }

        @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            if (app.rtc == view) app.closeRtc();
            return true;
        }
    }
}
