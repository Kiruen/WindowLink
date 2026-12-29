"""Validate invitations and launch a native viewer from legacy desktop panels."""
import asyncio
import ipaddress
import re


def validate(text):
    """Return a canonical link and a non-secret, human-readable default title."""
    link = text.strip()
    if link.startswith("wlrtc:"):
        from rtc_host import decode_link
        try:
            decode_link(link)
        except Exception:
            raise ValueError("独立邀请无效") from None
        return link, "WebRTC"
    match = re.fullmatch(
        r"(https?)://([0-9.]+):21129/?#([a-zA-Z0-9_-]{32})(?:\.([a-f0-9]{64}))?", link)
    if not match:
        raise ValueError("需要有效的邀请链接")
    scheme, address, token, pin = match.groups()
    ip = ipaddress.IPv4Address(address)
    if scheme == "https":
        from lan import private_address
        if not pin or not private_address(ip):
            raise ValueError("局域网邀请无效")
        token += "." + pin
    elif pin or ip not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("Tailscale 邀请无效")
    return f"{scheme}://{address}:21129/#{token}", address


def open_invite(text):
    from native_session import binary, sessions
    link, name = validate(text)
    if not binary():
        raise RuntimeError("未安装原生会话窗口")
    return asyncio.get_running_loop().create_task(sessions.open(link, name))
