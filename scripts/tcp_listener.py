"""验收用的小 TCP 监听器：用来模拟「目标存活 / 目标挂掉」的振荡。"""

import socket
import sys

port = int(sys.argv[1]) if len(sys.argv) > 1 else 4597
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", port))
srv.listen(8)
print(f"listening on {port}", flush=True)
while True:
    conn, _ = srv.accept()
    conn.close()
