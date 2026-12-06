"""User-defined UDP packets (serial.udp_packets), sent by serial-remote salvos and the settings page test.

  {name, host, port, format: "hex" | "ascii", data}

hex:   "01 02 FF", "0102ff" -- spaces, commas, ':' and '-' are ignored; an even number of hex digits.
ascii: text, sent as UTF-8; escapes \\r \\n \\t \\0 \\\\ and \\xNN (one byte).
host:  an IPv4 / IPv6 address (no name lookup, so a send never waits on DNS); x.x.x.255 etc. is a
       broadcast (SO_BROADCAST is set)."""
import ipaddress
import re
import socket

_HEX_SEP = re.compile(r"[\s,:\-]+")
_ESC = re.compile(r"\\(x[0-9a-fA-F]{2}|.)", re.S)
_ESC_MAP = {"r": b"\r", "n": b"\n", "t": b"\t", "0": b"\0", "\\": b"\\"}
MAX_LEN = 1400   # one Ethernet frame


def payload(fmt: str, data: str) -> bytes:
    """Bytes of a packet. Raises ValueError with a Korean message."""
    data = data or ""
    if fmt == "hex":
        h = _HEX_SEP.sub("", data)
        if not h or len(h) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", h):
            raise ValueError("HEX 는 16진수 두 자리씩이어야 합니다 (예: 01 02 FF)")
        out = bytes.fromhex(h)
    elif fmt == "ascii":
        if not data:
            raise ValueError("데이터가 비었습니다")
        parts, pos = [], 0
        for m in _ESC.finditer(data):
            parts.append(data[pos:m.start()].encode())
            e = m.group(1)
            if e[0] == "x" and len(e) == 3:
                parts.append(bytes([int(e[1:], 16)]))
            elif e in _ESC_MAP:
                parts.append(_ESC_MAP[e])
            else:
                raise ValueError(f"알 수 없는 이스케이프 \\{e} (\\r \\n \\t \\0 \\\\ \\xNN)")
            pos = m.end()
        parts.append(data[pos:].encode())
        out = b"".join(parts)
    else:
        raise ValueError(f"형식 '{fmt}' 는 hex 또는 ascii")
    if len(out) > MAX_LEN:
        raise ValueError(f"{len(out)} 바이트: 최대 {MAX_LEN} 바이트")
    return out


def check(pk: dict) -> bytes:
    """Validate one packet definition; returns its payload."""
    try:
        ipaddress.ip_address((pk.get("host") or "").strip())
    except ValueError:
        raise ValueError(f"목적지 '{pk.get('host')}' 는 IP 주소여야 합니다")
    port = pk.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"포트 {port} 는 1~65535")
    return payload(pk.get("format", "hex"), pk.get("data", ""))


def send(pk: dict, data: bytes | None = None) -> int:
    """Send now (non-blocking). Returns the byte count; raises OSError / ValueError."""
    data = check(pk) if data is None else data
    host = pk["host"].strip()
    fam = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
    with socket.socket(fam, socket.SOCK_DGRAM) as s:
        s.setblocking(False)
        if fam == socket.AF_INET:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        return s.sendto(data, (host, int(pk["port"])))
