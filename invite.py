"""Desktop invitation entry shared by Windows and Linux."""
import ipaddress
import re
import webbrowser
from urllib.parse import urlsplit


def open_invite(text):
    parts = urlsplit(text.strip())
    host = ipaddress.IPv4Address(parts.hostname or "")
    if (parts.scheme != "http" or host not in ipaddress.ip_network("100.64.0.0/10")
            or parts.netloc != f"{host}:21129" or parts.path not in ("", "/") or parts.query
            or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", parts.fragment)):
        raise ValueError("需要有效的 Tailscale 邀请链接")
    if not webbrowser.open(f"http://{host}:21129/#{parts.fragment}"):
        raise RuntimeError("无法打开默认浏览器")
