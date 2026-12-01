"""Shared demo access, not user accounts: signed, expiring HTTPS-only cookies."""
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

COOKIE_NAME = '__Host-roomproof-demo'
SESSION_SECONDS = 8 * 60 * 60
MAX_UNLOCK_BYTES = 2048

UNLOCK_HTML = '''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Unlock RoomProof</title>
<style>body{font:16px system-ui;background:#f7f7fb;color:#25243b;margin:0;padding:3rem 1rem}
main{max-width:25rem;margin:auto;padding:2rem;background:white;border:1px solid #e2e2ef;border-radius:16px}
h1{color:#5141c8}input,button{box-sizing:border-box;width:100%;padding:.8rem;margin:.6rem 0;border-radius:8px}
button{background:#5141c8;color:white;border:0}label{display:block}</style>
<main><h1>RoomProof</h1><p>AI suggests. You verify.</p>
<p>Controlled shared demo. Everyone with access can view the same inspections.
Use synthetic or explicitly approved demo data.</p>
<form method="post" action="/unlock"><label for="password">Demo password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required maxlength="256">
<button type="submit">Unlock demo</button></form>
<form method="post" action="/logout"><button type="submit">Lock this browser</button></form>
</main></html>'''


class DemoAccess:
    """ASGI gate covers mounted API and static content; never logs credentials."""

    def __init__(self, app, *, origin: str, password: str, session_secret: str):
        self.app = app
        self.origin = origin
        self.host = origin.split('://', 1)[1]
        self.password_digest = hashlib.sha256(password.encode()).digest()
        # Rotating either secret invalidates existing cookies. No password in token.
        self.key = hmac.digest(session_secret.encode(), self.password_digest, 'sha256')

    def issue(self) -> str:
        payload = f'v1.{int(time.time())}.{secrets.token_hex(16)}'
        return payload + '.' + hmac.new(self.key, payload.encode(), 'sha256').hexdigest()

    def valid(self, token: str) -> bool:
        if not re.fullmatch(r'v1\.[0-9]{1,12}\.[a-f0-9]{32}\.[a-f0-9]{64}', token):
            return False
        payload, signature = token.rsplit('.', 1)
        expected = hmac.new(self.key, payload.encode(), 'sha256').hexdigest()
        age = time.time() - int(payload.split('.')[1])
        return hmac.compare_digest(signature, expected) and 0 <= age < SESSION_SECONDS

    async def unlock(self, request: Request):
        if request.headers.get('content-type', '').split(';')[0].strip() != 'application/x-www-form-urlencoded':
            return JSONResponse({'error': 'Invalid unlock request'}, status_code=400)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_UNLOCK_BYTES:
                return JSONResponse({'error': 'Invalid unlock request'}, status_code=413)
            raw.extend(chunk)
        try:
            fields = parse_qs(raw.decode('utf-8'), strict_parsing=True, errors='strict', max_num_fields=2)
            values = fields.get('password', [])
            if len(values) != 1 or set(fields) != {'password'} or len(values[0]) > 256:
                raise ValueError()
            digest = hashlib.sha256(values[0].encode()).digest()
        except (ValueError, UnicodeError):
            return JSONResponse({'error': 'Invalid unlock request'}, status_code=400)
        if not hmac.compare_digest(digest, self.password_digest):
            return HTMLResponse(UNLOCK_HTML.replace('<form method="post" action="/unlock">',
                '<p role="alert">Unable to unlock. Check the demo password.</p><form method="post" action="/unlock">'), status_code=401)
        response = RedirectResponse('/', status_code=303)
        response.set_cookie(COOKIE_NAME, self.issue(), max_age=SESSION_SECONDS,
                            secure=True, httponly=True, samesite='strict', path='/')
        return response

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'lifespan':
            return await self.app(scope, receive, send)
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008})
        request = Request(scope, receive)
        path, method = scope['path'], scope['method']

        async def secured_send(message):
            if message['type'] == 'http.response.start':
                headers = [(k, v) for k, v in message.get('headers', []) if k.lower() != b'cache-control']
                headers.extend([
                    (b'cache-control', b'no-store'),
                    (b'x-content-type-options', b'nosniff'),
                    # Native form POSTs need their same-origin Origin preserved.
                    (b'referrer-policy', b'same-origin'),
                    (b'content-security-policy', b"default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
                ])
                message = {**message, 'headers': headers}
            await send(message)

        if path == '/healthz' and method in ('GET', 'HEAD'):
            response = JSONResponse({'status': 'ok'})
        elif request.headers.get('host', '') != self.host:
            response = JSONResponse({'error': 'Invalid host'}, status_code=400)
        elif method not in ('GET', 'HEAD', 'OPTIONS') and (
            request.headers.get('origin') != self.origin
            or request.headers.get('sec-fetch-site') == 'cross-site'
        ):
            response = JSONResponse({'error': 'Same-origin request required'}, status_code=403)
        elif path == '/unlock' and method in ('GET', 'HEAD'):
            response = HTMLResponse(UNLOCK_HTML)
        elif path == '/unlock' and method == 'POST':
            response = await self.unlock(request)
        elif path == '/logout' and method == 'POST':
            response = RedirectResponse('/unlock', status_code=303)
            response.delete_cookie(COOKIE_NAME, path='/', secure=True, httponly=True, samesite='strict')
        elif not self.valid(request.cookies.get(COOKIE_NAME, '')):
            response = (JSONResponse({'error': 'Demo access required'}, status_code=401)
                        if path == '/api' or path.startswith('/api/') or method not in ('GET', 'HEAD')
                        else RedirectResponse('/unlock', status_code=303))
        else:
            return await self.app(scope, receive, secured_send)
        await response(scope, receive, secured_send)
