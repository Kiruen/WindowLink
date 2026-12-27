package io.windowlink.mobile;

import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import javax.net.ssl.*;
import okhttp3.OkHttpClient;

final class LanTls {
    static OkHttpClient pinned(OkHttpClient client, String fingerprint) throws Exception {
        byte[] expected = new byte[32];
        for (int i = 0; i < expected.length; i++)
            expected[i] = (byte)Integer.parseInt(fingerprint.substring(2*i, 2*i+2), 16);
        X509TrustManager trust = new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            public void checkClientTrusted(X509Certificate[] chain, String type) throws CertificateException {
                throw new CertificateException("Client certificate not supported");
            }
            public void checkServerTrusted(X509Certificate[] chain, String type) throws CertificateException {
                if (chain == null || chain.length == 0) throw new CertificateException("Missing certificate");
                chain[0].checkValidity();
                try {
                    byte[] actual = MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());
                    if (!MessageDigest.isEqual(actual, expected)) throw new CertificateException("Invitation certificate mismatch");
                } catch (java.security.NoSuchAlgorithmException error) { throw new CertificateException(error); }
            }
        };
        SSLContext tls = SSLContext.getInstance("TLS");
        tls.init(null, new TrustManager[]{trust}, null);
        return client.newBuilder().sslSocketFactory(tls.getSocketFactory(), trust).build();
    }

    static boolean privateIp(String host) {
        if (!host.matches("[0-9]{1,3}([.][0-9]{1,3}){3}")) return false;
        String[] octets = host.split("[.]");
        for (String octet : octets) if (Integer.parseInt(octet) > 255) return false;
        int a = Integer.parseInt(octets[0]), b = Integer.parseInt(octets[1]);
        return a == 10 || a == 172 && b >= 16 && b <= 31 || a == 192 && b == 168;
    }
}
