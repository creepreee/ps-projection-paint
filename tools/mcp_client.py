"""Minimal client for the Blender MCP server (default port 9876)."""
import json
import socket


def send_command(command, params=None, host="localhost", port=9876, timeout=30.0):
    payload = {"type": command, "params": params or {}}
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.sendall(json.dumps(payload).encode("utf-8"))
        chunks = []
        while True:
            try:
                part = s.recv(65536)
            except socket.timeout:
                break
            if not part:
                break
            chunks.append(part)
            try:
                return json.loads(b"".join(chunks).decode("utf-8"))
            except json.JSONDecodeError:
                continue
    return {"status": "error", "message": "no or invalid response"}


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1]
    params = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(send_command(cmd, params), indent=2)[:4000])
