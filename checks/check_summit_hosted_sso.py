"""Hermetic app tests for the managed IAP build. No Google credentials or network."""
import os
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from google.auth import jwt
from google.auth.crypt import es256
from starlette.websockets import WebSocketDisconnect

from robot_view.summit import hosted_sso, live, server, sim_api

HOST = 'demo.example.test'
ORIGIN = 'https://' + HOST
AUD = '/projects/123456789/global/backendServices/987654321'
HEADER = 'x-goog-iap-jwt-assertion'


class HostedLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Only synthetic, in-memory fixtures; these keys never leave this process.
        key = ec.generate_private_key(ec.SECP256R1())
        cls.signer = es256.ES256Signer(key, key_id='fixture')
        cls.cert = key.public_key().public_bytes(serialization.Encoding.PEM,
                                                serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def setUp(self):
        env = patch.dict(os.environ, {'SUMMIT_IAP_HOST':HOST, 'SUMMIT_IAP_AUDIENCE':AUD,
                                     'GEMINI_BACKEND':'vertex', 'GOOGLE_CLOUD_PROJECT':'test-only',
                                     'GOOGLE_CLOUD_LOCATION':'global', 'SUMMIT_LIVE1_LOCATION':'global'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        keys = patch.object(hosted_sso.requests, 'get')
        self.fetch = keys.start()
        self.addCleanup(keys.stop)
        self.fetch.return_value.status_code = 200
        self.fetch.return_value.headers = {'Cache-Control':'public, max-age=3600'}
        self.fetch.return_value.json.return_value = {'fixture':self.cert}
        self.web = TestClient(server.create_app(hosted=True), base_url=ORIGIN)
        self.web.__enter__()
        self.addCleanup(self.web.__exit__, None, None, None)

    def headers(self, **override):
        now = int(time.time())
        claims = dict(iss='https://cloud.google.com/iap', aud=AUD, iat=now-5, exp=now+500,
                      hd='google.com', email='fixture@google.com', sub='synthetic-identity')
        claims.update(override)
        return {HEADER:jwt.encode(self.signer, claims).decode()}

    def test_configuration_is_required_for_managed_build(self):
        for host, aud in [('', AUD), ('*.example.test', AUD), ('other.run.app', AUD),
                          ('https://demo.example.test/', AUD), (HOST, ''), (HOST, 'any-client')]:
            with self.subTest(host=host, aud=aud), patch.dict(os.environ, SUMMIT_IAP_HOST=host, SUMMIT_IAP_AUDIENCE=aud):
                with self.assertRaises(ValueError):
                    server.create_app(hosted=True)
        self.fetch.assert_not_called()

    def test_native_iap_rejects_wrong_service_host_or_mode_at_startup(self):
        host = 'test-robot-123456789.us-central1.run.app'
        audience = '/projects/123456789/locations/us-central1/services/test-robot'
        config = dict(K_SERVICE='test-robot', SUMMIT_IAP_MODE='cloud-run',
                      SUMMIT_IAP_HOST=host, SUMMIT_IAP_AUDIENCE=audience)
        for overrides in [dict(K_SERVICE=''), dict(K_SERVICE='another-service'),
                          dict(SUMMIT_IAP_MODE='unknown'), dict(SUMMIT_IAP_MODE='backend-service'),
                          dict(SUMMIT_IAP_AUDIENCE=AUD), dict(SUMMIT_IAP_AUDIENCE=audience+'/extra'),
                          dict(SUMMIT_IAP_HOST='other.run.app'), dict(SUMMIT_IAP_HOST=HOST),
                          dict(SUMMIT_IAP_HOST=host.replace('123456789','123456780')),
                          dict(SUMMIT_IAP_HOST=host.replace('us-central1','asia-east2'))]:
            with self.subTest(overrides=overrides), patch.dict(os.environ, {**config, **overrides}):
                with self.assertRaises(ValueError):
                    server.create_app(hosted=True)
        self.fetch.assert_not_called()

    def test_native_iap_two_viewers_and_both_websockets(self):
        audience = '/projects/123456789/locations/us-central1/services/test-robot'
        room = MagicMock()
        room.frame.return_value = {'ok':True}

        async def connected(ws, simulation, stream):
            await ws.accept()
            await ws.send_json({'ok':True})
            await ws.close()

        for host in ('test-robot-123456789.us-central1.run.app', 'test-robot.corp.google.com'):
            origin = 'https://' + host
            with self.subTest(host=host), patch.dict(os.environ, K_SERVICE='test-robot',
                    SUMMIT_IAP_MODE='cloud-run', SUMMIT_IAP_HOST=host, SUMMIT_IAP_AUDIENCE=audience), \
                    patch.object(sim_api.SimulationRoom, 'get', new=AsyncMock(return_value=room)) as get, \
                    patch.object(live, 'live_chat', side_effect=connected), \
                    TestClient(server.create_app(hosted=True), base_url=origin) as web:
                for invalid in ({}, self.headers(), self.headers(aud=audience, hd='example.test'),
                                self.headers(aud=audience, email='test@example.test'),
                                self.headers(aud=audience.replace('123456789', '987654321'))):
                    self.assertEqual(web.get('/',headers=invalid).status_code,403)
                    for path in ('/ws/sim','/ws/live?model=live38'):
                        with self.assertRaises(WebSocketDisconnect):
                            with web.websocket_connect(f'wss://{host}{path}',headers={**invalid,'origin':origin}):
                                self.fail('Unauthorized viewer')
                get.assert_not_awaited()
                for n in (1,2):
                    signed = self.headers(aud=audience, email=f'fixture{n}@google.com', sub=f'viewer-{n}')
                    for path in ('/', '/art/gemini.svg', '/api/status'):
                        self.assertEqual(web.get(path, headers=signed).status_code,200)
                    self.assertEqual(web.get('https://other.corp.google.com/', headers=signed).status_code,403)
                    for path in ('/ws/sim','/ws/live?model=live38'):
                        with web.websocket_connect(f'wss://{host}{path}',headers={**signed,'origin':origin}) as ws:
                            self.assertEqual(ws.receive_json(),{'ok':True})
                        with self.assertRaises(WebSocketDisconnect):
                            with web.websocket_connect(f'wss://{host}{path}',headers={**signed,'origin':ORIGIN}):
                                self.fail('Cross-origin upgrade')

    def test_anonymous_page_static_api_and_actions_denied(self):
        for path in ('/', '/index.html', '/art/gemini.svg', '/vendor/three.module.js', '/api/status',
                     '/api/rps/today', '/api/sim/scene', '/api/sim/hand'):
            with self.subTest(path=path):
                response = self.web.get(path)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertEqual(self.web.post('/api/sim/stop', headers={'origin':ORIGIN}).status_code, 403)
        self.fetch.assert_not_called()

    def test_domain_issuer_audience_lifetime_and_subject(self):
        now = int(time.time())
        for fields in [{'hd':None}, {'hd':'other.test'}, {'email':'someone@gmail.com'},
                       {'email':'fixture@google.com.example.test'}, {'sub':''}, {'aud':AUD+'9'},
                       {'iss':'other'}, {'iat':now-800,'exp':now-300}, {'iat':now+150}, {'exp':now+1200}]:
            with self.subTest(fields=fields):
                self.assertEqual(self.web.get('/api/status',headers=self.headers(**fields)).status_code,403)
        self.fetch.assert_called_once()

    def test_two_distinct_domain_members_without_per_user_configuration(self):
        for n in (1,2):
            headers = self.headers(email=f'fixture{n}@google.com',sub=f'test-{n}')
            for path in ('/', '/art/gemini.svg', '/api/status', '/api/sim/table'):
                response = self.web.get(path, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn('set-cookie',response.headers)
                self.assertNotIn(f'fixture{n}@google.com',response.text)
        self.fetch.assert_called_once_with('https://www.gstatic.com/iap/verify/public_key',timeout=5,allow_redirects=False)

    def test_signed_in_colleagues_can_load_the_same_ui_and_switch_accounts(self):
        # Browser module URLs include the current build ID and must be protected
        # just like the HTML entry point. Never grant access based on a cookie.
        first = self.headers(email='fixture1@google.com', sub='viewer-1')
        second = self.headers(email='fixture2@google.com', sub='viewer-2')
        page = self.web.get('/', headers=first)
        self.assertEqual(page.status_code, 200)
        prefix = page.text.split('rel="modulepreload" href="')[1].split('/main.js"')[0]
        self.assertTrue(prefix.startswith('/ui/'))
        for path in (f'{prefix}/main.js', f'{prefix}/hand-worker.js', '/api/rps/today'):
            with self.subTest(path=path):
                for headers in (first, second):
                    self.assertEqual(self.web.get(path, headers=headers).status_code, 200)
                self.assertEqual(self.web.get(path).status_code, 403)
        self.assertEqual(self.web.get('/',headers=second).text, page.text)
        self.assertEqual(self.fetch.call_count, 1)

    def test_unknown_signing_key_and_key_service_unavailable_fail_closed(self):
        self.fetch.return_value.status_code = 503
        self.assertEqual(self.web.get('/',headers=self.headers()).status_code,503)
        self.assertEqual(self.web.get('/',headers=self.headers()).status_code,503)
        self.fetch.assert_called_once()
        keys = hosted_sso.PublicKeys()
        self.fetch.return_value.status_code = 200
        self.assertIn('fixture',keys.get('fixture'))
        with patch.object(hosted_sso.time,'monotonic',return_value=time.monotonic()+40):
            self.fetch.return_value.json.return_value = {'rotated':self.cert}
            self.assertIn('rotated',keys.get('rotated'))

    def test_wrong_certificate_is_rejected(self):
        other = ec.generate_private_key(ec.SECP256R1())
        self.fetch.return_value.json.return_value = {'fixture':other.public_key().public_bytes(
            serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode()}
        self.assertEqual(self.web.get('/',headers=self.headers()).status_code,403)

    def test_host_and_mutation_origin(self):
        headers = self.headers()
        self.assertEqual(self.web.get('https://other.example.test/',headers=headers).status_code,403)
        with patch.object(server.Hands, 'prepare') as prepare:
            for origin in ('https://other.example.test','http://localhost:8011','null',''):
                self.assertEqual(self.web.post('/api/gesture/prepare',headers={**headers,'origin':origin}).status_code,403)
            prepare.assert_not_called()
            self.assertEqual(self.web.post('/api/gesture/prepare',headers={**headers,'origin':ORIGIN}).status_code,200)

    def test_websocket_upgrade_checks_both_routes_before_model_or_sim(self):
        room = MagicMock()
        room.frame.return_value = {'ok':True}
        room.stop.return_value = None
        async def connected(ws, simulation, stream):
            await ws.accept()
            await ws.send_json({'ok':True})
            await ws.close()
        with patch.object(sim_api.SimulationRoom,'get',new=AsyncMock(return_value=room)) as get, \
                patch.object(live,'live_chat',side_effect=connected):
            for path in ('/ws/sim', '/ws/live?model=live38', '/ws/live?model=live1', '/ws/live?model=er2'):
                url = f'wss://{HOST}{path}'
                for headers in [{'origin':ORIGIN}, {**self.headers(hd='example.test'),'origin':ORIGIN},
                                {**self.headers(),'origin':'http://localhost:8011'}, self.headers()]:
                    with self.assertRaises(WebSocketDisconnect) as close:
                        with self.web.websocket_connect(url,headers=headers):
                            self.fail('unauthorized upgrade')
                    self.assertEqual(close.exception.code,1008)
                get.assert_not_awaited()
                for n in (1, 2):
                    signed = self.headers(email=f'fixture{n}@google.com', sub=f'viewer-{n}')
                    with self.web.websocket_connect(url, headers={**signed, 'origin':ORIGIN}) as ws:
                        self.assertEqual(ws.receive_json(), {'ok':True})
                    get.assert_awaited_once()
                    get.reset_mock()
