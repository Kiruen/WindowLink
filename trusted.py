"""Explicit, device-bound Windows desktop access over Tailscale."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import secrets
import time

from aiohttp import ClientSession, ClientTimeout, web


def address(ip):
    return ipaddress.IPv4Address(ip) in ipaddress.ip_network("100.64.0.0/10")


def identity(data, ip):
    own = data["Self"]
    for p in data.get("Peer", {}).values():
        if (own.get("ID") and p.get("ID") and p["ID"] != own["ID"] and p.get("Online")
                and own.get("UserID") and own["UserID"] == p.get("UserID")
                and not p.get("Tags") and not own.get("Tags")
                and ip in (p.get("TailscaleIPs") or []) and address(ip)):
            return [own["ID"], p["ID"], str(own["UserID"])]
    return None


class Trusted:
    def __init__(self, capture, path=None):
        self.capture = capture
        self.path = path or Path(os.environ["LOCALAPPDATA"]) / "WindowLink" / "trusted.json"
        self.tickets = {}
        try:
            stored = json.loads(self.path.read_text(encoding="utf8"))
            self.entries = stored if isinstance(stored, dict) else {}
        except (OSError, ValueError):
            self.entries = {}

    async def lookup(self, ip):
        data = json.loads(await self.capture("tailscale","status","--json"))
        binding = identity(data, ip)
        if not binding:
            raise ValueError("只支持同一账号下在线的个人设备")
        node = json.loads(await self.capture("tailscale","whois","--json",ip))
        if (node["Node"]["StableID"] != binding[1] or str(node["UserProfile"]["ID"]) != binding[2]):
            raise ValueError("设备身份已变更，请重新确认")
        return binding

    def update(self, ip, binding):
        entries = dict(self.entries)
        if binding:
            entries[ip] = binding
        else:
            entries.pop(ip, None)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries),encoding="utf8")
        tmp.replace(self.path)
        self.entries = entries
        self.tickets.pop(ip,None)

    async def verify(self, ip):
        try:
            return ip in self.entries and await self.lookup(ip) == self.entries.get(ip)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, asyncio.TimeoutError):
            return False

    async def issue(self, share, request):
        ip = request.remote
        if (request.headers.get("X-WindowLink-Desktop")!="1" or request.headers.get("Origin")
                or not await self.verify(ip)):
            raise web.HTTPForbidden()
        if share.paused or share.done.is_set() or not share.control:
            return web.Response(status=423)
        if share.connection is not None:
            raise web.HTTPConflict()
        ticket = secrets.token_urlsafe(24)
        self.tickets[ip] = (share, ticket, time.monotonic()+120)
        return web.json_response({"ticket":ticket})

    def accepts(self, share, ip, token):
        item = self.tickets.get(ip)
        return bool(item and item[0] is share and ip in self.entries and time.monotonic()<item[2]
                    and not share.paused and share.control and not share.done.is_set()
                    and secrets.compare_digest(item[1].encode(),token.encode()))


async def invitation(ip):
    if not address(ip):
        raise ValueError("请选择 Tailscale 设备")
    origin=f"http://{ip}:21129"
    async with ClientSession(timeout=ClientTimeout(total=12),trust_env=False) as client:
        async with client.post(origin+"/desktop-access",headers={"X-WindowLink-Desktop":"1"},
                               allow_redirects=False) as response:
            if response.status==409:
                raise ValueError("对方已有远控会话，请先断开")
            if response.status==423:
                raise ValueError("对方已暂停或关闭远程操作")
            if response.status!=200:
                raise ValueError("请在对方的「我的设备」中允许本机控制，并保持个人共享开启")
            token=(await response.json())["ticket"]
            return origin+"/#"+token
