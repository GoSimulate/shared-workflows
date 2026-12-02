import base64
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class EcrLoginHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        if not self.headers.get("X-Amz-Target", "").endswith(".GetAuthorizationToken"):
            self.send_error(400)
            return
        token = base64.b64encode(b"AWS:local-registry-fixture").decode()
        payload = json.dumps({"authorizationData": [{
            "authorizationToken": token,
            "proxyEndpoint": f"http://{os.environ['TEST_REGISTRY']}",
            "expiresAt": 4102444800,
        }]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), EcrLoginHandler) as server:
        Path(os.environ["TEST_ENDPOINT_FILE"]).write_text(f"http://127.0.0.1:{server.server_port}")
        server.serve_forever()
