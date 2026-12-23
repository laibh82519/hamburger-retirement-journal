"""One-time loopback-only OAuth helper. The user selects the downloaded client JSON.

No credential, token, authorization code or private filename is returned in HTML/logs.
Run locally; never deploy this helper with the public website.
"""
import argparse
import base64
import hashlib
from pathlib import Path
import http.server
import json
import secrets
import urllib.parse
import urllib.request
from .authorize_google import SCOPES
from .run import save_private


class AuthorizationServer(http.server.HTTPServer):
    def __init__(self, address, output):
        self.output = Path(output)
        self.csrf = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(64)
        self.client = None
        self.completed = False
        super().__init__(address, Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def page(self, body, status=200):
        payload = ('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                   '<title>漢堡每日更新｜一次性 Google 授權</title><style>body{font:16px/1.9 system-ui;background:#f7f6f1;color:#283a31;max-width:620px;margin:70px auto;padding:24px}button,a{color:#52644b}input,button{font:inherit;padding:10px}button{display:block;margin-top:20px}small{color:#6f7968}</style>' + body + '</html>').encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        route = urllib.parse.urlsplit(self.path)
        if route.path == '/':
            if self.server.completed:
                return self.page('<h1>Google 授權已完成</h1><p>憑證已安全儲存在此電腦的私人目錄，沒有公開。請回到 Codex 回覆「Google 授權完成」，後續 GitHub Secrets、部署及驗收會由助理處理。</p>')
            return self.page('<h1>Google 一次性授權</h1><p>請選擇剛下載的 Google「桌面應用程式」OAuth JSON 檔。檔案只送到這台電腦的本機服務，不會送進聊天或公開網站。</p>'
                             '<input id="client" type="file" accept=".json,application/json"><details><summary>或使用本機用戶端 JSON</summary><textarea id="client-json" rows="4" style="width:100%" autocomplete="off" spellcheck="false"></textarea></details><button id="continue">讀取檔案並前往 Google 授權</button><p id="status" role="status"></p>'
                             '<small>用途：讓此獨立 GitHub 儲存庫的每日工作讀取私人 Drive 資料，並在隱藏 appDataFolder 保存有效比對基準。憑證後續會存入該儲存庫的 GitHub Secrets。</small>'
                             '<script>document.getElementById("continue").onclick=async()=>{const file=document.getElementById("client").files[0];const pasted=document.getElementById("client-json").value;if(!file&&!pasted){document.getElementById("status").textContent="請先選擇 JSON 檔";return;}try{const response=await fetch("/client",{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":' + json.dumps(self.server.csrf) + '},body:file?await file.text():pasted});const result=await response.json();if(!response.ok)throw Error();location.href=result.authorization_url;}catch(e){document.getElementById("status").textContent="檔案格式不符，請選擇 Google 桌面 OAuth 用戶端 JSON。";}};</script>')
        if route.path == '/callback':
            query = urllib.parse.parse_qs(route.query)
            if not self.server.client or not secrets.compare_digest(query.get('state', [''])[0], self.server.nonce) or 'code' not in query:
                return self.page('<h1>未完成授權</h1><p>授權被取消或驗證碼無效。沒有儲存憑證。請回到首頁重試。</p><a href="/">返回</a>', 400)
            client = self.server.client
            payload = urllib.parse.urlencode({'client_id': client['client_id'], 'client_secret': client['client_secret'], 'code': query['code'][0],
                                               'code_verifier': self.server.verifier, 'redirect_uri': self.redirect_uri(), 'grant_type': 'authorization_code'}).encode()
            try:
                with urllib.request.urlopen('https://oauth2.googleapis.com/token', data=payload, timeout=30) as response:
                    tokens = json.load(response)
                required = set(SCOPES.split())
                if 'refresh_token' not in tokens or not required.issubset(set(tokens.get('scope', '').split())):
                    raise ValueError()
                save_private(self.server.output, {'client_id': client['client_id'], 'client_secret': client['client_secret'], 'refresh_token': tokens['refresh_token']})
                self.server.completed = True
                self.server.client = None
            except Exception:
                return self.page('<h1>授權未完成</h1><p>需要核准 Drive 讀取及 appDataFolder 兩種權限。沒有公開任何憑證；請回首頁重試。</p><a href="/">返回</a>', 400)
            return self.page('<h1>Google 授權已完成</h1><p>長期授權已安全寫入私人目錄，沒有顯示或公開。請回到 Codex 回覆「Google 授權完成」。接下來的 GitHub Secrets、雲端部署與驗收由助理處理。</p>')
        return self.page('<h1>找不到此頁</h1>', 404)

    def redirect_uri(self):
        return f'http://127.0.0.1:{self.server.server_port}/callback'

    def do_POST(self):
        origin = f'http://127.0.0.1:{self.server.server_port}'
        if self.path != '/client' or self.headers.get('Origin') != origin or not secrets.compare_digest(self.headers.get('X-CSRF-Token', ''), self.server.csrf):
            return self.page('Rejected', 403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length < 64000:
                raise ValueError()
            client = json.loads(self.rfile.read(length))['installed']
            if not client['client_id'].endswith('.apps.googleusercontent.com') or not isinstance(client['client_secret'], str) or not client['client_secret']:
                raise ValueError()
            self.server.client = {key: client[key] for key in ('client_id', 'client_secret')}
            save_private(self.server.output.parent / 'client-secret.json', {'installed': self.server.client})
            challenge = base64.urlsafe_b64encode(hashlib.sha256(self.server.verifier.encode()).digest()).decode().rstrip('=')
            params = {'client_id': client['client_id'], 'redirect_uri': self.redirect_uri(), 'response_type': 'code', 'scope': SCOPES,
                      'access_type': 'offline', 'prompt': 'consent', 'state': self.server.nonce, 'code_challenge': challenge, 'code_challenge_method': 'S256'}
            payload = json.dumps({'authorization_url': 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode(params)}).encode()
            status = 200
        except Exception:
            payload, status = b'{"error":"INVALID_DESKTOP_CLIENT"}', 400
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--output', default='.private/google-oauth.json')
    args = parser.parse_args()
    server = AuthorizationServer(('127.0.0.1', args.port), args.output)
    print(f'Local authorization helper: http://127.0.0.1:{server.server_port}', flush=True)
    server.serve_forever()
