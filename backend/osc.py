"""Minimal OSC 1.0 over UDP (no dependency): receiver (handler(address, args, src) per message) and
encode() for messages we send (status feedback, backend/osc_feedback.py)."""
import asyncio
import struct


def _str(b: bytes, i: int):
    j = b.index(b"\0", i)
    return b[i:j].decode("utf-8", "replace"), (j + 4) & ~3


def _pad(b: bytes) -> bytes:
    return b + b"\0" * (4 - len(b) % 4)   # OSC string: NUL-terminated, padded to 4 bytes


def encode(addr: str, args=()) -> bytes:
    """One OSC message; args: int -> i, float -> f, bool -> T/F, None -> N, str -> s."""
    tags, data = ",", b""
    for a in args:
        if isinstance(a, bool):
            tags += "T" if a else "F"
        elif a is None:
            tags += "N"
        elif isinstance(a, int):
            tags += "i"; data += struct.pack(">i", a)
        elif isinstance(a, float):
            tags += "f"; data += struct.pack(">f", a)
        else:
            tags += "s"; data += _pad(str(a).encode())
    return _pad(addr.encode()) + _pad(tags.encode()) + data


def parse(b: bytes):
    if b.startswith(b"#bundle\0"):
        i = 16
        while i + 4 <= len(b):
            n = struct.unpack_from(">i", b, i)[0]
            yield from parse(b[i + 4:i + 4 + n])
            i += 4 + n
        return
    addr, i = _str(b, 0)
    if i >= len(b):
        yield addr, []
        return
    tags, i = _str(b, i)
    args = []
    for c in tags[1:]:
        if c == "i":
            args.append(struct.unpack_from(">i", b, i)[0]); i += 4
        elif c == "f":
            args.append(struct.unpack_from(">f", b, i)[0]); i += 4
        elif c == "h":
            args.append(struct.unpack_from(">q", b, i)[0]); i += 8
        elif c == "d":
            args.append(struct.unpack_from(">d", b, i)[0]); i += 8
        elif c == "s":
            s, i = _str(b, i); args.append(s)
        elif c == "T":
            args.append(True)
        elif c == "F":
            args.append(False)
        elif c == "N":
            args.append(None)
        elif c == "b":
            n = struct.unpack_from(">i", b, i)[0]
            args.append(b[i + 4:i + 4 + n]); i += (4 + n + 3) & ~3
    yield addr, args


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, handler):
        self.handler = handler

    def datagram_received(self, data, addr):
        try:
            for a, args in parse(data):
                self.handler(a, args, addr)
        except (ValueError, struct.error):
            pass


async def listen(port: int, handler, host: str = "0.0.0.0"):
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(handler), local_addr=(host, port))
    return transport
