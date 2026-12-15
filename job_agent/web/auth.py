"""Access token and network address rules of the dashboard.

Loopback needs no token. Any other address needs one: it is made once (random, 256 bits), kept in
the private data folder, and sent by the browser as a cookie. The token is never logged.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import socket
from pathlib import Path

TOKEN_FILE = "dashboard-token.txt"
COOKIE = "ja_token"
LOOPBACK = "127.0.0.1"


class AccessError(Exception):
    pass


def load_or_create_token(data_dir: Path) -> str:
    """The access token of this installation: read from the private folder, made on first use."""
    path = Path(data_dir) / TOKEN_FILE
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    path.write_bytes((token + "\n").encode("utf-8"))
    try:
        os.chmod(path, 0o600)  # on Windows this only clears the read-only flag; the folder is his
    except OSError:
        pass
    return token


def token_matches(given: str | None, token: str | None) -> bool:
    if not token:
        return True
    return bool(given) and hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


# loopback, the three private ranges of a home network, and the Tailscale range (M5); nothing else
_ALLOWED = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "::1/128", "fc00::/7")]


def check_bind_address(host: str) -> None:
    """Only this machine, a private home network address, or a Tailscale address may be served."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise AccessError(f"Not an IP address: {host!r}") from None
    if ip.is_unspecified:
        raise AccessError("0.0.0.0 would open every network of this PC: give the home network address instead.")
    if not any(ip in net for net in _ALLOWED if net.version == ip.version):
        raise AccessError(f"{host} is not a private address: the dashboard is never served to the internet.")


def lan_address() -> str:
    """The IPv4 address of this PC on the home network (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: the system only chooses the outgoing interface
            return s.getsockname()[0]
        except OSError:
            raise AccessError("No home network address found: give one with --host.") from None


def allowed_hosts(bind_host: str) -> list[str]:
    """Host header values the app answers to (the address it is bound to, this PC's names)."""
    names = {LOOPBACK, "localhost", "[::1]", bind_host.lower()}
    name = socket.gethostname().lower()
    if name:
        names |= {name, f"{name}.local"}
    return sorted(names)
