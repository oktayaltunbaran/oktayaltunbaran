"""Saf Python WebSocket istemcisi (RFC 6455; yalniz stdlib: socket + ssl). H2, docs/PANEL_HIZ_PROMPT.md.

Yalniz panelin canli fiyat akisi icin: borsanin herkese acik fiyat yayinini OKUR (anahtar, emir yok).
- TLS sertifikasi ve ana bilgisayar adi dogrulanir (ssl.create_default_context).
- El sikismada Sec-WebSocket-Accept dogrulanir; istemci cerceveleri maskelenir, sunucununkiler maskesiz olmali.
- Ping'e pong; kapanis cercevesine kapanisla cevap; parcali (fragmented) mesajlar birlestirilir.
- Tek mesaj en fazla MAX_MESSAGE bayt (bellek korumasi). Zaman asimi kismi cerceveyi kaybetmez (tampon).
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
from typing import Optional
from urllib.parse import urlparse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1 << 20   # 1 MiB
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def _tls_context() -> ssl.SSLContext:
    """Dogrulamali TLS; Termux'ta sistem deposu yoksa ccxt/requests ile gelen certifi deposu."""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
    return ctx


class WSError(Exception):
    pass


class WSClosed(WSError):
    pass


def accept_key(key: str) -> str:
    # RFC 6455'in zorunlu kildigi SHA-1; guvenlik icin degil, yalniz el sikisma dogrulamasi
    return base64.b64encode(hashlib.sha1((key + GUID).encode(), usedforsecurity=False).digest()).decode()


def encode_frame(opcode: int, payload: bytes, mask: bool = True, fin: bool = True) -> bytes:
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head += bytes([mbit | n])
    elif n < 1 << 16:
        head += bytes([mbit | 126]) + struct.pack("!H", n)
    else:
        head += bytes([mbit | 127]) + struct.pack("!Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class WebSocket:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self._buf = b""
        self._frag: Optional[bytearray] = None
        self._frag_op = 0
        self.closed = False

    # ---------------------------------------------------------------- baglanti
    @classmethod
    def connect(cls, url: str, timeout: float = 10.0, headers: Optional[dict] = None) -> "WebSocket":
        u = urlparse(url)
        if u.scheme not in ("ws", "wss") or not u.hostname:
            raise WSError("geçersiz WebSocket adresi")
        port = u.port or (443 if u.scheme == "wss" else 80)
        sock = socket.create_connection((u.hostname, port), timeout=timeout)
        try:
            if u.scheme == "wss":
                sock = _tls_context().wrap_socket(sock, server_hostname=u.hostname)
            key = base64.b64encode(os.urandom(16)).decode()
            path = (u.path or "/") + (("?" + u.query) if u.query else "")
            host = u.hostname + (f":{u.port}" if u.port else "")
            lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
                     f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", "User-Agent: orion-panel"]
            lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WSError("el sıkışma sırasında bağlantı kapandı")
                resp += chunk
                if len(resp) > 16384:
                    raise WSError("el sıkışma yanıtı çok büyük")
            head, _, rest = resp.partition(b"\r\n\r\n")
            hl = head.decode("latin-1").split("\r\n")
            if len(hl[0].split()) < 2 or hl[0].split()[1] != "101":
                raise WSError(f"WebSocket reddedildi: {hl[0][:80]}")
            hdr = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in hl[1:])}
            if hdr.get("upgrade", "").lower() != "websocket" or hdr.get("sec-websocket-accept") != accept_key(key):
                raise WSError("WebSocket el sıkışması doğrulanamadı")
            ws = cls(sock)
            ws._buf = rest
            return ws
        except Exception:
            sock.close()
            raise

    def settimeout(self, t: Optional[float]) -> None:
        self.sock.settimeout(t)

    # ---------------------------------------------------------------- gonderme
    def _send(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WSClosed("kapali")
        self.sock.sendall(encode_frame(opcode, payload, mask=True))

    def send_text(self, text: str) -> None:
        self._send(OP_TEXT, text.encode())

    def close(self, code: int = 1000) -> None:
        if not self.closed:
            try:
                self._send(OP_CLOSE, struct.pack("!H", code))
            except OSError:
                pass
            self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    # ---------------------------------------------------------------- alma
    def _frame(self):
        """Tamponda tam bir cerceve varsa (fin, opcode, payload) ve tampondan cikarir; yoksa None."""
        b = self._buf
        if len(b) < 2:
            return None
        fin, op = b[0] & 0x80, b[0] & 0x0F
        if b[0] & 0x70:
            raise WSError("RSV bitleri desteklenmiyor")
        if b[1] & 0x80:
            raise WSError("sunucu çerçevesi maskeli (protokol hatası)")
        n, i = b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, i = struct.unpack("!H", b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, i = struct.unpack("!Q", b[2:10])[0], 10
        if n > MAX_MESSAGE:
            raise WSError("mesaj çok büyük")
        if len(b) < i + n:
            return None
        self._buf = b[i + n:]
        return bool(fin), op, b[i:i + n]

    def recv(self) -> Optional[str]:
        """Bir metin/ikili mesaj doner; zaman asiminda None (kismi veri tamponda kalir).
        Ping'e pong'u kendisi verir; kapanista WSClosed."""
        while True:
            fr = self._frame()
            if fr is None:
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    return None
                if not chunk:
                    self.closed = True
                    raise WSClosed("bağlantı kapandı")
                self._buf += chunk
                if len(self._buf) > MAX_MESSAGE + 16:
                    raise WSError("mesaj çok büyük")
                continue
            fin, op, data = fr
            if op == OP_PING:
                self._send(OP_PONG, data)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                try:
                    self._send(OP_CLOSE, data[:2])
                except OSError:
                    pass
                self.closed = True
                raise WSClosed("sunucu kapattı")
            if op in (OP_TEXT, OP_BIN):
                if self._frag is not None:
                    raise WSError("parçalı mesaj bitmeden yeni mesaj")
                if fin:
                    return data.decode("utf-8", "replace")
                self._frag, self._frag_op = bytearray(data), op
                continue
            if op == OP_CONT:
                if self._frag is None:
                    raise WSError("beklenmeyen devam çerçevesi")
                self._frag += data
                if len(self._frag) > MAX_MESSAGE:
                    raise WSError("mesaj çok büyük")
                if fin:
                    out, self._frag = bytes(self._frag), None
                    return out.decode("utf-8", "replace")
                continue
            raise WSError(f"bilinmeyen opcode {op}")
