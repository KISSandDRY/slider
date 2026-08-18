#!/usr/bin/env python3

from http.server import BaseHTTPRequestHandler, HTTPServer
import subprocess
import socket
import secrets

WAYLAND = True

if WAYLAND:
    NEXT_CMD = ["ydotool", "key", "106:1", "106:0"]  # Right Arrow
    PREV_CMD = ["ydotool", "key", "105:1", "105:0"]  # Left Arrow
else:
    NEXT_CMD = ["xdotool", "key", "Right"]
    PREV_CMD = ["xdotool", "key", "Left"]

# 1. Generate a secure, 16-character random token for this session
TOKEN = secrets.token_urlsafe(16)

# Track the IP of the first device that connects
AUTHORIZED_IP = None

# Notice the double curly braces {{ }} to escape CSS/JS inside an f-string
PAGE = f"""
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Presentation Remote</title>
<style>
body {{
    margin:0;
    background:#111;
    display:flex;
    flex-direction:column;
    height:100vh;
    font-family:sans-serif;
}}
button {{
    flex:1;
    font-size:12vw;
    border:none;
    color:white;
}}
#prev {{ background:#1565c0; }}
#next {{ background:#2e7d32; }}
button:active {{
    filter:brightness(70%);
}}
</style>
</head>
<body>
<button id="prev" onclick="fetch('/{TOKEN}/prev',{{method:'POST'}})">Left</button>
<button id="next" onclick="fetch('/{TOKEN}/next',{{method:'POST'}})">Right</button>
</body>
</html>
"""

class Handler(BaseHTTPRequestHandler):
    
    def _is_authorized(self):
        global AUTHORIZED_IP
        client_ip = self.client_address[0]
        
        # Check if the URL contains the secret token
        if TOKEN in self.path:
            # 2. Lock to the first IP address that successfully provides the token
            if AUTHORIZED_IP is None:
                AUTHORIZED_IP = client_ip
                print(f"[SECURE] Remote locked to your device IP: {AUTHORIZED_IP}")
            
            # Allow only if the IP matches the locked IP
            if client_ip == AUTHORIZED_IP:
                return True
                
        return False

    def do_GET(self):
        if self.path == f"/{TOKEN}" and self._is_authorized():
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE.encode())
        else:
            # Silently drop unauthorized scanners or wrong tokens
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"Forbidden")

    def do_POST(self):
        if self._is_authorized():
            if self.path == f"/{TOKEN}/next":
                subprocess.run(NEXT_CMD)
                self.send_response(204)
            elif self.path == f"/{TOKEN}/prev":
                subprocess.run(PREV_CMD)
                self.send_response(204)
            else:
                self.send_response(404)
        else:
            self.send_response(403)
            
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
PORT = 41458

print("="*40)
print("🔒 SECURE PRESENTATION REMOTE STARTED")
print("="*40)
print("Open exactly this URL on your phone:")
print(f"http://{local_ip()}:{PORT}/{TOKEN}\n")
print("Waiting for first connection...")

try:
    HTTPServer((HOST, PORT), Handler).serve_forever()
except KeyboardInterrupt:
    print("\nShutting down remote.")
