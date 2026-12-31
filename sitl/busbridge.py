"""The phone's stand-in for a test guest whose Python has no GObject: the stand-in (ivx-phone-plugin's
tests/standins, on its private bus) runs on this machine, and the guest's ivx-phone reaches that bus through an ssh
-R forward of a unix socket. D-Bus's EXTERNAL check then sees this machine's user, not the guest's: this bridge
takes the forwarded connections and puts this machine's uid into the client's one AUTH EXTERNAL line; every other
byte goes through as it is. No file descriptor crosses ssh, so the stand-in's audio agent is not served.

    python3 busbridge.py LISTEN_SOCKET BUS_SOCKET
"""
import os
import selectors
import socket
import sys


def rewrite_auth(first, uid):
    """The client's first bytes with its AUTH EXTERNAL's id (hex of the uid's digits) made this machine's."""
    want = str(uid).encode().hex().encode()
    head, sep, rest = first.partition(b"\r\n")
    if not sep:
        return None
    nul = head[:1] == b"\0"
    line = head[1:] if nul else head
    parts = line.split(b" ")
    if len(parts) == 3 and parts[0] == b"AUTH" and parts[1] == b"EXTERNAL":
        line = b"AUTH EXTERNAL " + want
    return (b"\0" if nul else b"") + line + sep + rest


def pump(client, bus_path, uid):
    up = socket.socket(socket.AF_UNIX)
    up.connect(bus_path)
    first = b""
    while True:
        chunk = client.recv(4096)
        if not chunk:
            client.close(), up.close()
            return
        first += chunk
        out = rewrite_auth(first, uid)
        if out is not None:
            up.sendall(out)
            break
    sel = selectors.DefaultSelector()
    sel.register(client, selectors.EVENT_READ, up)
    sel.register(up, selectors.EVENT_READ, client)
    while True:
        for key, _ in sel.select():
            data = key.fileobj.recv(65536)
            if not data:
                client.close(), up.close()
                return
            key.data.sendall(data)


def main():
    listen, bus = sys.argv[1], sys.argv[2]
    if os.path.exists(listen):
        os.unlink(listen)
    s = socket.socket(socket.AF_UNIX)
    s.bind(listen)
    os.chmod(listen, 0o600)
    s.listen(8)
    uid = os.getuid()
    while True:
        c, _ = s.accept()
        if os.fork() == 0:
            s.close()
            try:
                pump(c, bus, uid)
            finally:
                os._exit(0)
        c.close()
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass


if __name__ == "__main__":
    main()
