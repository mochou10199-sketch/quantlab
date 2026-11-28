"""Zero-dependency RFC 6455 TLS WebSocket client for Binance USDⓈ-M 1s MarkPrice stream.

Subscribes to `wss://fstream.binance.com/ws/!markPrice@arr@1s`:
- Parses RFC 6455 frames (including 16-bit & 64-bit extended lengths and fragmented frames)
- Automatically replies to server PING (0x9) with masked client PONG (0xA)
- Pushes sub-second mark prices & funding rates into memory and triggers instant conditional order checks
- Automatic exponential-backoff reconnect with seamless HTTP REST fallback when offline.
"""
import base64
import json
import os
import socket
import ssl
import struct
import threading
import time
from datetime import datetime, timezone


def _iso_now():
    return datetime.now(timezone.utc).isoformat()


def build_ws_client_frame(payload_bytes, opcode=0xA):
    """Build a client-to-server masked RFC 6455 frame (e.g. PONG 0xA or CLOSE 0x8)."""
    mask_key = os.urandom(4)
    length = len(payload_bytes)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack('!H', length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack('!Q', length))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload_bytes))
    return bytes(header) + masked


def read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError('WebSocket EOF')
        buf.extend(chunk)
    return bytes(buf)


def recv_ws_frame(sock):
    """Read a single RFC 6455 frame from socket, returning (fin, opcode, payload_bytes)."""
    b1, b2 = read_exact(sock, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack('!H', read_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack('!Q', read_exact(sock, 8))[0]
    if length > 8_000_000:
        raise ValueError('WebSocket frame exceeds 8MB safety limit')
    mask_key = read_exact(sock, 4) if masked else None
    payload = read_exact(sock, length) if length else b''
    if mask_key:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return fin, opcode, payload


class BinanceMarkPriceStream:
    def __init__(self, universe_symbols, on_tick_callback=None, host='fstream.binance.com', port=443, path='/ws/!markPrice@arr@1s'):
        self.universe = set(universe_symbols)
        self.on_tick = on_tick_callback
        self.host = host
        self.port = port
        self.path = path
        self._lock = threading.Lock()
        self._quotes = {}  # symbol -> {'markPrice': float, 'indexPrice': float, 'fundingRate': float, 'updatedAtMono': float, 'asOf': str}
        self.connected = False
        self.messages_received = 0
        self.reconnect_count = 0
        self.last_message_at = None
        self.last_error = None

    def latest_quotes(self, max_age=5.0):
        now_m = time.monotonic()
        with self._lock:
            return {
                sym: dict(val)
                for sym, val in self._quotes.items()
                if now_m - val['updatedAtMono'] <= max_age
            }

    def status(self):
        with self._lock:
            active_syms = len(self._quotes)
        return {
            'connected': self.connected,
            'mode': 'wss_1s_push' if self.connected else 'rest_fallback',
            'endpoint': f'wss://{self.host}{self.path}',
            'trackedSymbols': active_syms,
            'messagesReceived': self.messages_received,
            'reconnectCount': self.reconnect_count,
            'lastMessageAt': self.last_message_at,
            'lastError': self.last_error,
        }

    def ingest_payload(self, text):
        """Parse Binance `!markPrice@arr@1s` JSON array and update live memory map."""
        rows = json.loads(text)
        if not isinstance(rows, list):
            return 0
        now_m = time.monotonic()
        now_iso = _iso_now()
        updated = {}
        for item in rows:
            sym = item.get('s')
            if sym not in self.universe:
                continue
            mp = float(item.get('p') or 0.0)
            if mp <= 0:
                continue
            updated[sym] = {
                'markPrice': mp,
                'indexPrice': float(item.get('i') or mp),
                'fundingRate': float(item.get('r') or 0.0),
                'updatedAtMono': now_m,
                'asOf': now_iso,
            }
        if updated:
            with self._lock:
                self._quotes.update(updated)
                self.messages_received += 1
                self.last_message_at = now_iso
            if self.on_tick:
                try:
                    self.on_tick(updated)
                except Exception:
                    pass
        return len(updated)

    def _connect_and_listen(self, stop_event):
        key_bytes = base64.b64encode(os.urandom(16)).decode('ascii')
        ctx = ssl.create_default_context()
        raw_sock = socket.create_connection((self.host, self.port), timeout=8.0)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=self.host)
        tls_sock.settimeout(15.0)
        try:
            req = (
                f'GET {self.path} HTTP/1.1\r\n'
                f'Host: {self.host}\r\n'
                f'Upgrade: websocket\r\n'
                f'Connection: Upgrade\r\n'
                f'Sec-WebSocket-Key: {key_bytes}\r\n'
                f'Sec-WebSocket-Version: 13\r\n'
                f'User-Agent: binance-derivatives-trading-usds-futures/1.0.0 (Skill)\r\n\r\n'
            )
            tls_sock.sendall(req.encode('ascii'))
            resp_buf = bytearray()
            while b'\r\n\r\n' not in resp_buf:
                chunk = tls_sock.recv(1024)
                if not chunk:
                    raise ConnectionError('Handshake closed prematurely')
                resp_buf.extend(chunk)
                if len(resp_buf) > 16384:
                    raise ValueError('Handshake response too large')
            header_part = bytes(resp_buf).split(b'\r\n\r\n', 1)[0].decode('latin1', errors='replace')
            first_line = header_part.split('\r\n', 1)[0]
            if ' 101 ' not in first_line:
                raise ConnectionError(f'WebSocket upgrade rejected: {first_line}')

            self.connected = True
            self.last_error = None
            fragments = bytearray()

            while not stop_event.is_set():
                fin, opcode, payload = recv_ws_frame(tls_sock)
                if opcode == 0x8:  # CLOSE
                    break
                if opcode == 0x9:  # PING -> send masked PONG
                    tls_sock.sendall(build_ws_client_frame(payload, opcode=0xA))
                    continue
                if opcode == 0xA:  # PONG
                    continue
                if opcode in (0x1, 0x2, 0x0):
                    fragments.extend(payload)
                    if fin:
                        msg_text = bytes(fragments).decode('utf-8', errors='replace')
                        fragments.clear()
                        self.ingest_payload(msg_text)
        finally:
            self.connected = False
            try:
                tls_sock.close()
            except Exception:
                pass

    def start(self, stop_event):
        def _loop():
            backoff = 1.5
            while not stop_event.is_set():
                try:
                    self._connect_and_listen(stop_event)
                    backoff = 1.5
                except Exception as exc:
                    self.connected = False
                    self.last_error = str(exc)[:120]
                    self.reconnect_count += 1
                    stop_event.wait(min(20.0, backoff))
                    backoff = min(20.0, backoff * 1.8)
        threading.Thread(target=_loop, daemon=True, name='binance-ws-markprice').start()
