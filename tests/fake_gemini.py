"""A tiny fake of the Gemini REST API (for offline tests). Behaviour is chosen by the API key:
   good      -> works      bad -> 400 API key not valid     daily -> 429 daily quota     rate -> first call 429 then ok
Models listed: gemini-3.1-flash-lite, gemini-3.6-flash, gemini-2.5-pro (so the default gemini-3.5-flash-lite is 'missing')."""
import json, os, sys, threading, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from promo_finder.llm import MockModel

MODELS = ["gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-2.5-pro"]
SEEN = {"rate": 0, "calls": 0, "last_body": None}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, obj):
        d = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)

    def _auth(self):
        k = self.headers.get("x-goog-api-key", "")
        if k == "bad" or not k:
            self._send(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT"}}); return None
        if k == "daily":
            self._send(429, {"error": {"code": 429, "message": "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier", "status": "RESOURCE_EXHAUSTED"}}); return None
        if k == "rate" and SEEN["rate"] == 0:
            SEEN["rate"] = 1
            self._send(429, {"error": {"code": 429, "message": "Rate limit. Please retry in 1s", "details": [{"retryDelay": "1s"}]}}); return None
        return k

    def do_GET(self):
        if not self._auth(): return
        self._send(200, {"models": [{"name": "models/" + m, "displayName": m.replace("-", " ").title(), "supportedGenerationMethods": ["generateContent"]} for m in MODELS]
                         + [{"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n).decode("utf-8"))
        if not self._auth(): return
        m = re.search(r"/models/([^:]+):generateContent", self.path)
        if not m or m.group(1) not in MODELS:
            return self._send(404, {"error": {"code": 404, "message": f"models/{m.group(1) if m else '?'} is not found for API version v1beta"}})
        SEEN["calls"] += 1; SEEN["last_body"] = body
        system = body["systemInstruction"]["parts"][0]["text"]; user = body["contents"][0]["parts"][0]["text"]
        text, tin, tout = MockModel.respond(system, user)
        self._send(200, {"candidates": [{"content": {"parts": [{"text": "(thinking)", "thought": True}, {"text": text}]}}],
                         "usageMetadata": {"promptTokenCount": tin, "candidatesTokenCount": tout}})


def start():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/v1beta"
