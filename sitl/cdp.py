"""The pages' text, by QtWebEngine's debugging port (a test guest's only: QTWEBENGINE_REMOTE_DEBUGGING by a /run drop-in,
forwarded to this machine). Python's own library only: the port's page list, one websocket, Runtime.evaluate.

    python3 cdp.py PORT [URL-PART]       the visible text of each page whose address has URL-PART
"""
import base64
import json
import os
import socket
import struct
import sys
import urllib.parse
import urllib.request


def pages(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as r:
        return [p for p in json.load(r) if p.get("type") == "page"]


def _send(s, text):
    data = text.encode()
    mask = os.urandom(4)
    head = bytes([0x81])
    n = len(data)
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else \
        bytes([0x80 | 127]) + struct.pack(">Q", n)
    s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _recv_exact(s, n):
    b = b""
    while len(b) < n:
        chunk = s.recv(n - len(b))
        if not chunk:
            raise OSError("the page's socket closed")
        b += chunk
    return b


def _recv(s):
    text = b""
    while True:
        b0, b1 = _recv_exact(s, 2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", _recv_exact(s, 2))[0]
        elif n == 127:
            n = struct.unpack(">Q", _recv_exact(s, 8))[0]
        payload = _recv_exact(s, n)
        if b0 & 0x0F == 0x8:
            raise OSError("the page closed the socket")
        if b0 & 0x0F in (0x1, 0x0):
            text += payload
            if b0 & 0x80:
                return text.decode(errors="replace")


def evaluate(ws_url, expression, timeout=10, await_promise=False):
    u = urllib.parse.urlparse(ws_url)
    with socket.create_connection((u.hostname, u.port), timeout=timeout) as s:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += _recv_exact(s, 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("the page refused the websocket")
        _send(s, json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expression, "returnByValue": True,
                                                                          "awaitPromise": await_promise}}))
        while True:
            m = json.loads(_recv(s))
            if m.get("id") == 1:
                return ((m.get("result") or {}).get("result") or {}).get("value")


# the visible text, shadow roots included (a page's own element draws inside one: nina-domain-card)
DEEP_TEXT = """(function deep(n) {
  let out = [];
  for (const c of n.childNodes) {
    if (c.nodeType === 3) { if (c.textContent.trim()) out.push(c.textContent.trim()); continue; }
    if (c.nodeType !== 1 || ["SCRIPT", "STYLE", "TEMPLATE"].includes(c.tagName)) continue;
    const st = getComputedStyle(c);
    if (st.display === "none" || st.visibility === "hidden") continue;
    if (c.shadowRoot) out.push(deep(c.shadowRoot));
    out.push(deep(c));
  }
  return out.filter(Boolean).join("\\n");
})(document.body || document)"""


def text(port, url_part):
    """{url: its body's visible text} of the pages whose address has url_part; the port's addresses are rewritten to
    the forwarded port."""
    out = {}
    for p in pages(port):
        if url_part in p.get("url", ""):
            ws = p["webSocketDebuggerUrl"]
            u = urllib.parse.urlparse(ws)
            out[p["url"]] = evaluate(u._replace(netloc=f"127.0.0.1:{port}").geturl(), DEEP_TEXT)
    return out


if __name__ == "__main__":
    for url, t in text(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "").items():
        print("==", url)
        print(t)
