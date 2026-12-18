"""Testes de hospedagem simulada: rede loopback e banco SQLite temporário apenas."""
import http.client
import json
import os
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import auth
import server


class HostedHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: getattr(server, k, None) for k in ('DB', 'DEMO', 'DATABASE_URL', 'PORT', 'HOSTED', 'PUBLIC_HOST', 'PUBLIC_ORIGIN')}
        server.DB = Path(self.tmp.name) / 'isolado.sqlite3'
        server.DATABASE_URL = ''
        server.DEMO = False
        server.HOSTED = True
        server.PUBLIC_ORIGIN, server.PUBLIC_HOST = server.validate_public_origin('https://example.test')
        auth.SESSIONS.clear(); auth.FAILED.clear()
        server.setup()
        self.password = secrets.token_urlsafe(24)
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.PORT = self.http.server_port
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown(); self.http.server_close(); self.thread.join()
        self.tmp.cleanup()
        for k, v in self.saved.items(): setattr(server, k, v)
        auth.SESSIONS.clear(); auth.FAILED.clear()

    def request(self, method, path, headers=None, data=None):
        c = http.client.HTTPConnection('127.0.0.1', server.PORT, timeout=5)
        c.putrequest(method, path, skip_host=True)
        defaults = [('Host', 'example.test'), ('X-Forwarded-Proto', 'https')]
        for k, v in (defaults if headers is None else headers): c.putheader(k, v)
        if data is not None:
            body = json.dumps(data).encode()
            c.putheader('Content-Type', 'application/json')
            c.putheader('Content-Length', str(len(body)))
        else: body = None
        c.endheaders(body)
        r = c.getresponse(); status = r.status; out_headers = dict(r.getheaders()); content = r.read()
        c.close()
        return status, out_headers, json.loads(content) if content else None

    def test_01_host_and_proxy_headers_are_required_for_get(self):
        bad = [[], [('Host','example.test')], [('Host','evil.test'),('X-Forwarded-Proto','https')],
               [('Host','example.test'),('X-Forwarded-Proto','http')],
               [('Host','example.test'),('Host','evil.test'),('X-Forwarded-Proto','https')],
               [('Host','example.test'),('X-Forwarded-Proto','https'),('X-Forwarded-Proto','https')]]
        for headers in bad:
            with self.subTest(headers=headers): self.assertEqual(self.request('GET','/api/auth/status',headers)[0],403)
        self.assertEqual(self.request('GET','/api/auth/status')[0],200)

    def test_02_bootstrap_blocked_even_for_allowed_origin(self):
        headers=[('Host','example.test'),('X-Forwarded-Proto','https'),('Origin','https://example.test')]
        status, _, _ = self.request('POST','/api/auth/bootstrap',headers,{'username':'invasor','password':self.password})
        self.assertEqual(status,403)
        with server.connect() as c: self.assertIsNone(c.execute('SELECT 1 FROM users').fetchone())

    def test_03_private_initialization_is_single_use(self):
        self.assertEqual(server.initialize_admin('admin_teste',self.password),'admin_teste')
        with self.assertRaises(ValueError): server.initialize_admin('segundo',self.password)
        with server.connect() as c:
            rows=c.execute('SELECT username,role FROM users').fetchall()
            self.assertEqual(len(rows),1); self.assertEqual(rows[0]['role'],'Administrador')
        self.assertEqual(auth.SESSIONS,{})

    def test_04_csrf_login_cookies_and_logout(self):
        server.initialize_admin('admin_teste',self.password)
        payload={'username':'admin_teste','password':self.password}
        default=[('Host','example.test'),('X-Forwarded-Proto','https')]
        for extras in ([], [('Origin','null')], [('Origin','https://evil.test')],
                       [('Origin','https://example.test'),('Origin','https://example.test')]):
            with self.subTest(extras=extras):
                self.assertEqual(self.request('POST','/api/auth/login',default+extras,payload)[0],403)
        good=default+[('Origin','https://example.test')]
        status, headers, _=self.request('POST','/api/auth/login',good,payload)
        self.assertEqual(status,200)
        cookie=headers['Set-Cookie']
        for flag in ('Secure','HttpOnly','SameSite=Strict'): self.assertIn(flag,cookie)
        session=cookie.split(';',1)[0]
        self.assertEqual(self.request('POST','/api/auth/logout',default+[('Cookie',session)],{})[0],403)
        status,headers,_=self.request('POST','/api/auth/logout',good+[('Cookie',session)],{})
        self.assertEqual(status,200); self.assertIn('Secure',headers['Set-Cookie']); self.assertIn('Max-Age=0',headers['Set-Cookie'])


class HostedConfigTests(unittest.TestCase):
    def setUp(self):
        self.saved={k:getattr(server,k,None) for k in ('DB','DEMO','DATABASE_URL','PORT','HOSTED','PUBLIC_HOST','PUBLIC_ORIGIN')}
    def tearDown(self):
        for k,v in self.saved.items(): setattr(server,k,v)

    def test_public_origin_validation(self):
        for value in ('', 'http://example.test','https://example.test/', 'https://*.test',
                      'https://user@example.test', 'https://example.test:443', 'https://example.test:0',
                      'https://example.test:65536','https://example.test/path','https://example.test?x=1',
                      'https://example.test\n','https://bad..test','https://Example.test'):
            with self.subTest(value=value), self.assertRaises(ValueError): server.validate_public_origin(value)
        self.assertEqual(server.validate_public_origin('https://example.test:8443'),('https://example.test:8443','example.test:8443'))

    def run_main(self, env, argv=()):
        with patch.dict(os.environ,env,clear=True), patch('sys.argv',['server.py',*argv]), patch('sys.stdin.isatty',return_value=False), patch.object(server,'setup') as setup:
            with self.assertRaises(SystemExit): server.main()
            setup.assert_not_called()

    def test_invalid_configuration_fails_before_setup(self):
        envs=[{'PORT':'1234'}, {'ZUPI_HOSTED':'true'}, {'ZUPI_HOSTED':'1'},
              {'ZUPI_HOSTED':'1','PORT':'abc','ZUPI_PUBLIC_ORIGIN':'https://example.test'},
              {'ZUPI_HOSTED':'1','PORT':'8080','ZUPI_PUBLIC_ORIGIN':'http://example.test'},
              {'ZUPI_HOSTED':'1','PORT':'8080','ZUPI_PUBLIC_ORIGIN':'https://example.test'},
              {'ZUPI_HOSTED':'1','PORT':'0','ZUPI_PUBLIC_ORIGIN':'https://example.test'}]
        for env in envs:
            with self.subTest(env=env): self.run_main(env)
        self.run_main({'ZUPI_HOSTED':'1','PORT':'8080','ZUPI_PUBLIC_ORIGIN':'https://example.test','DATABASE_URL':'postgresql://test'},['--port','9999'])
        self.run_main({},['--init-admin'])

    def test_private_init_from_interactive_terminal(self):
        password=secrets.token_urlsafe(24)
        with patch.dict(os.environ,{},clear=True), patch('sys.argv',['server.py','--init-admin']), patch('sys.stdin.isatty',return_value=True), patch.object(server,'setup'), patch('builtins.input',return_value='admin_teste'), patch.object(server.getpass,'getpass',side_effect=[password,password]), patch.object(server,'initialize_admin') as initialize, patch.object(server,'ThreadingHTTPServer') as http:
            server.main()
            initialize.assert_called_once_with('admin_teste',password)
            http.assert_not_called()

    def test_hosted_bind_uses_platform_port(self):
        env={'ZUPI_HOSTED':'1','PORT':'4321','ZUPI_PUBLIC_ORIGIN':'https://example.test','DATABASE_URL':'postgresql://test'}
        with patch.dict(os.environ,env,clear=True), patch('sys.argv',['server.py']), patch.object(server,'setup'), patch.object(server,'ThreadingHTTPServer') as http:
            server.main()
            http.assert_called_once_with(('0.0.0.0',4321),server.Handler)
        server.HOSTED=False


if __name__ == '__main__': unittest.main()
