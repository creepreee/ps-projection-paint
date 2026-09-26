"""Send a local .py file to the running Blender via the MCP socket and print the result."""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_client import send_command

path = sys.argv[1]
timeout = int(sys.argv[2]) if len(sys.argv) > 2 else 1800
with open(path, "r", encoding="utf-8") as f:
    code = f.read()

resp = send_command("execute_code", {"code": code}, timeout=timeout)
print(resp.get("status"))
res = resp.get("result", resp)
if isinstance(res, dict):
    print(res.get("result", res))
else:
    print(res)
