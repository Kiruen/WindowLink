package io.windowlink.mobile;

import java.net.URI;
import java.util.Locale;

final class SessionRules {
    private SessionRules() {}

    static final class Direct {
        final String host, origin, token, pin;
        Direct(String link) {
            URI uri = URI.create(link);
            host = uri.getHost();
            String fragment = uri.getRawFragment();
            origin = uri.getScheme() + "://" + host + ":21129";
            if (host == null || fragment == null ||
                    !(link.equals(origin + "/#" + fragment) || link.equals(origin + "#" + fragment)) ||
                    !host.matches("(0|[1-9][0-9]{0,2})([.](0|[1-9][0-9]{0,2})){3}"))
                throw new IllegalArgumentException();
            String[] parts = host.split("[.]");
            for (String part : parts) if (Integer.parseInt(part)>255) throw new IllegalArgumentException();
            int a = Integer.parseInt(parts[0]), b = Integer.parseInt(parts[1]);
            boolean lan = a==10 || a==172 && b>=16 && b<=31 || a==192 && b==168;
            if ("https".equals(uri.getScheme()) && lan && fragment.matches("[a-zA-Z0-9_-]{32}[.][0-9a-f]{64}")) {
                token = fragment.substring(0,32);
                pin = fragment.substring(33);
            } else if ("http".equals(uri.getScheme()) && a==100 && b>=64 && b<=127
                    && fragment.matches("[a-zA-Z0-9_-]{32}")) {
                token = fragment;
                pin = "";
            } else throw new IllegalArgumentException();
        }

        String label() { return (pin.isEmpty() ? "Tailscale" : "局域网 TLS") + "  ·  " + host; }
    }

    static boolean matches(String query, String name, String host) {
        String text = (name + " " + host).toLowerCase(Locale.ROOT);
        for (String word : query.trim().toLowerCase(Locale.ROOT).split("\\s+"))
            if (!text.contains(word)) return false;
        return true;
    }

    static int characters(String text) { return text.codePointCount(0,text.length()); }

    static String duration(long ms) {
        long sec = (Math.max(0,ms)+999)/1000;
        return String.format(Locale.ROOT,"%d:%02d",sec/60,sec%60);
    }
}
