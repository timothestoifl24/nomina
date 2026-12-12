"""A client for dnsdist's console protocol.

The console is how dnsdist is changed at runtime: every line sent is executed
as Lua inside the running process, exactly as ``dnsdist -c`` does. The panel
uses it to apply the managed configuration live and to read what only the
console offers (top clients, the query ring buffer, dynamic block lists).

The protocol, as implemented by dnsdist-console.cc:

1. The client sends 24 random bytes (its nonce); the server answers with its
   own 24.
2. Each side derives two nonces by splicing the halves: the client *reads*
   with ``ours[:12] + theirs[12:]`` and *writes* with ``theirs[:12] + ours[12:]``.
3. Every message is libsodium ``crypto_secretbox`` (XSalsa20-Poly1305) under
   the shared key, framed by a 32-bit big-endian length. After each message
   the nonce used for it is incremented: its first four bytes, read as a
   big-endian counter.

The key is the base64 value given to ``setKey()``; it never leaves the
container, because the console listens on loopback only.
"""

from __future__ import annotations

import base64
import socket
import struct

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox
from nacl.utils import random as nacl_random

NONCE_BYTES = SecretBox.NONCE_SIZE  # 24
HALF = NONCE_BYTES // 2


class ConsoleError(RuntimeError):
    """The console could not be reached, or refused the exchange."""


def _increment(nonce: bytes) -> bytes:
    (counter,) = struct.unpack("!I", nonce[:4])
    return struct.pack("!I", (counter + 1) & 0xFFFFFFFF) + nonce[4:]


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks, remaining = [], size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConsoleError("dnsdist closed the console connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class DnsdistConsole:
    """One authenticated console session. Use as a context manager."""

    def __init__(self, host: str, port: int, key_b64: str, timeout: float = 5.0):
        try:
            key = base64.b64decode(key_b64.strip(), validate=True)
        except (ValueError, TypeError) as exc:
            raise ConsoleError("the dnsdist console key is not valid base64") from exc
        if len(key) != SecretBox.KEY_SIZE:
            raise ConsoleError(f"the dnsdist console key must be {SecretBox.KEY_SIZE} bytes")
        self._box = SecretBox(key)
        self._address = (host, port)
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._read_nonce = b""
        self._write_nonce = b""

    def __enter__(self) -> DnsdistConsole:
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def connect(self) -> None:
        try:
            sock = socket.create_connection(self._address, timeout=self._timeout)
        except OSError as exc:
            raise ConsoleError(f"cannot reach the dnsdist console: {exc}") from exc
        ours = nacl_random(NONCE_BYTES)
        try:
            sock.sendall(ours)
            theirs = _recv_exact(sock, NONCE_BYTES)
        except OSError as exc:
            sock.close()
            raise ConsoleError(f"dnsdist console handshake failed: {exc}") from exc
        self._read_nonce = ours[:HALF] + theirs[HALF:]
        self._write_nonce = theirs[:HALF] + ours[HALF:]
        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def run(self, command: str) -> str:
        """Execute one console line and return what dnsdist printed."""
        if self._sock is None:
            self.connect()
        assert self._sock is not None
        sealed = self._box.encrypt(command.encode("utf-8"), self._write_nonce).ciphertext
        self._write_nonce = _increment(self._write_nonce)
        try:
            self._sock.sendall(struct.pack("!I", len(sealed)) + sealed)
            (length,) = struct.unpack("!I", _recv_exact(self._sock, 4))
            payload = _recv_exact(self._sock, length) if length else b""
        except (OSError, struct.error) as exc:
            self.close()
            raise ConsoleError(f"dnsdist console exchange failed: {exc}") from exc
        if not payload:
            self._read_nonce = _increment(self._read_nonce)
            return ""
        try:
            plain = self._box.decrypt(payload, self._read_nonce)
        except CryptoError as exc:
            self.close()
            raise ConsoleError(
                "dnsdist rejected the console key (the response did not decrypt)"
            ) from exc
        self._read_nonce = _increment(self._read_nonce)
        return plain.decode("utf-8", errors="replace")


def from_config(config) -> DnsdistConsole:
    """The console described by DNSDIST_CONSOLE_ADDRESS / DNSDIST_CONSOLE_KEY."""
    address = config.get("DNSDIST_CONSOLE_ADDRESS") or "127.0.0.1:5199"
    host, _, port = address.rpartition(":")
    key = config.get("DNSDIST_CONSOLE_KEY") or ""
    if not key:
        raise ConsoleError("DNSDIST_CONSOLE_KEY is not set")
    return DnsdistConsole(host.strip("[]") or "127.0.0.1", int(port), key)
