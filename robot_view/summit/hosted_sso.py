"""Extra, fail-closed authorization for a managed IAP demo, not a login proxy.

The approved HTTPS frontend authenticates the browser and obtains Google consent.
Every request here must carry that frontend's signed assertion, including the
initial upgrade of both WebSockets. No user profiles or local sessions are kept.
"""
from __future__ import annotations

import asyncio
import os
import re
import threading
import time

from google.auth import exceptions, jwt
import requests
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse


_KEYS_URL = 'https://www.gstatic.com/iap/verify/public_key'
_ISSUER = 'https://cloud.google.com/iap'
_HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
_AUDIENCE = re.compile(r'/projects/[1-9][0-9]*/global/backendServices/[1-9][0-9]*')
_RUN_AUDIENCE = re.compile(
    r'/projects/(?P<number>[1-9][0-9]*)/locations/(?P<region>[a-z]+-[a-z]+[0-9]+)/services/'
    r'(?P<service>[a-z](?:[a-z0-9-]{0,47}[a-z0-9])?)'
)


class KeysUnavailable(Exception):
    pass


class PublicKeys:
    """Cache only Google's public verification keys, never assertions or claims."""
    def __init__(self):
        self._lock = threading.Lock()
        self._certs = {}
        self._expire = self._refresh_after = 0.0

    def get(self, kid):
        with self._lock:
            now = time.monotonic()
            if now < self._expire and (kid in self._certs or now < self._refresh_after):
                return self._certs
            if now < self._refresh_after:
                raise KeysUnavailable
            self._refresh_after = now + 5
            try:
                response = requests.get(_KEYS_URL, timeout=5, allow_redirects=False)
                if response.status_code != 200:
                    raise KeysUnavailable
                certs = response.json()
                if not isinstance(certs, dict) or not certs or not all(isinstance(k, str) and isinstance(v, str)
                                                                       for k, v in certs.items()):
                    raise KeysUnavailable
                match = re.search(r'\bmax-age=(\d+)', response.headers.get('Cache-Control', ''), re.I)
                ttl = min(3600, int(match[1])) if match else 300
            except (requests.RequestException, ValueError) as error:
                raise KeysUnavailable from error
            self._certs = certs
            self._expire = now + ttl
            self._refresh_after = min(self._expire, now + 30)
            return certs


class HostedSSO:
    def __init__(self, app, *, host, audience):
        self.app = app
        self.host = host
        self.audience = audience
        self.keys = PublicKeys()

    def _allowed(self, assertion):
        if not assertion or len(assertion) > 16384:
            return False
        try:
            header = jwt.decode_header(assertion)
            if not isinstance(header, dict) or header.get('alg') != 'ES256':
                return False
            kid = header.get('kid')
            if not isinstance(kid, str) or not kid:
                return False
            claims = jwt.decode(assertion, certs=self.keys.get(kid), audience=self.audience,
                                clock_skew_in_seconds=30)
            email = claims.get('email')
            issued, expires = claims['iat'], claims['exp']
            return (claims.get('iss') == _ISSUER and claims.get('aud') == self.audience
                    and type(issued) is int and type(expires) is int and 0 < expires-issued <= 660
                    and isinstance(claims.get('sub'), str) and bool(claims['sub'])
                    and claims.get('hd') == 'google.com' and isinstance(email, str)
                    and re.fullmatch(r'[^@\s]+@google\.com', email, re.ASCII | re.I) is not None)
        except (exceptions.GoogleAuthError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return False

    async def __call__(self, scope, receive, send):
        if scope['type'] not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        websocket = scope['type'] == 'websocket'
        origin_required = websocket or scope['method'] not in ('GET', 'HEAD', 'OPTIONS')
        assertions = headers.getlist('x-goog-iap-jwt-assertion')
        status = 403
        if (headers.getlist('host') == [self.host] and len(assertions) == 1
                and (not origin_required or headers.getlist('origin') == ['https://' + self.host])):
            try:
                allowed = await asyncio.to_thread(self._allowed, assertions[0])
            except KeysUnavailable:
                status = 503
            else:
                if allowed:
                    return await self.app(scope, receive, send)
        if websocket:
            await send({'type':'websocket.close', 'code':1008})
            return
        text = '暂时无法验证 Google 登录，请稍后重试。' if status == 503 else '请从指定的演示入口使用 @google.com 工作账号登录。'
        await PlainTextResponse(text, status_code=status, headers={'Cache-Control':'no-store'})(scope, receive, send)


def install(app):
    host = os.environ.get('SUMMIT_IAP_HOST', '').strip().lower()
    audience = os.environ.get('SUMMIT_IAP_AUDIENCE', '').strip()
    mode = os.environ.get('SUMMIT_IAP_MODE', 'backend-service').strip()
    if not _HOST.fullmatch(host) or len(host) > 253:
        raise ValueError('SUMMIT_IAP_HOST must be the exact approved HTTPS hostname')
    if mode == 'cloud-run':
        # Only an explicitly configured service can use the native audience.
        # Never derive the trusted host, audience or project from the request.
        target = _RUN_AUDIENCE.fullmatch(audience)
        if not target or target['service'] != os.environ.get('K_SERVICE'):
            raise ValueError('IAP audience must identify this Cloud Run service')
        run_host = f"{target['service']}-{target['number']}.{target['region']}.run.app"
        if host != run_host and not host.endswith(('.corp.google.com', '.googleplex.com')):
            raise ValueError('Expected the matching Cloud Run hostname or an approved internal hostname')
    elif mode == 'backend-service':
        if host.endswith('.run.app') or not _AUDIENCE.fullmatch(audience):
            raise ValueError('Expected the IAP load balancer hostname and backend service audience')
    else:
        raise ValueError('Unknown SUMMIT_IAP_MODE')
    app.state.hosted_origin = 'https://' + host
    app.add_middleware(HostedSSO, host=host, audience=audience)
