#!/usr/bin/env python3

from http.server import BaseHTTPRequestHandler, HTTPServer
import subprocess
import socket

WAYLAND = True

if WAYLAND:
    NEXT_CMD = ["ydotool", "key", "106:1", "106:0"]  # Right Arrow
    PREV_CMD = ["ydotool", "key", "105:1", "105:0"]  # Left Arrow
else:
    NEXT_CMD = ["xdotool", "key", "Right"]
    PREV_CMD = ["xdotool", "key", "Left"]


PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Presentation Remote</title>
<style>
body {
    margin:0;
    background:#111;
    display:flex;
    flex-direction:column;
    height:100vh;
    font-family:sans-serif;
}
button {
    flex:1;
    font-size:12vw;
    border:none;
    color:white;
}
#prev { background:#1565c0; }
#next { background:#2e7d32; }
button:active {
    filter:brightness(70%);
}
</style>
</head>
<body>
<button id="prev" onclick="fetch('/prev',{method:'POST'})">Left</button>
<button id="next" onclick="fetch('/next',{method:'POST'})">Right</button>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def do_POST(self):
        if self.path == "/next":
            subprocess.run(NEXT_CMD)
        elif self.path == "/prev":
            subprocess.run(PREV_CMD)

        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    finally:
        s.close()


HOST = "0.0.0.0"
PORT = 8080

print(f"Open http://{local_ip()}:{PORT} on your phone")

HTTPServer((HOST, PORT), Handler).serve_forever()
