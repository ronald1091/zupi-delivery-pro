"""Troca de senha e senha temporária obrigatória."""
import json
import secrets
import tempfile
import threading
import unittest
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

import auth
import server


class PasswordChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.DB = Path(cls.tmp.name) / 'pw.sqlite3'; server.DEMO = True; server.DATABASE_URL = ''
        server.setup()
        cls.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.PORT = cls.http.server_port
        cls.base = 'http://127.0.0.1:' + str(server.PORT)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True); cls.thread.start()
        cls.temp = 'Temporaria-' + secrets.token_hex(4)
        server.initialize_admin('admin', cls.temp)
        with server.LOCK, server.connect() as c:
            uid = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()['id']
            c.execute('INSERT INTO auth_must_change(user_id) VALUES(?)', (uid,))

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown(); cls.http.server_close(); cls.thread.join(); cls.tmp.cleanup()

    def call(self, opener, path, data=None):
        req = Request(self.base + path, data=json.dumps(data).encode() if data is not None else None,
                      headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with opener.open(req) as r: return r.status, json.load(r)
        except HTTPError as e: return e.code, json.load(e)

    def test_temporary_password_forces_change(self):
        o = build_opener(HTTPCookieProcessor(CookieJar()))
        status, body = self.call(o, '/api/auth/login', {'username': 'admin', 'password': self.temp})
        self.assertEqual(status, 200); self.assertTrue(body['must_change'])
        status, body = self.call(o, '/api/state')
        self.assertEqual((status, body.get('code')), (403, 'PASSWORD_CHANGE_REQUIRED'))
        self.assertEqual(self.call(o, '/api/auth/change-password', {'current_password': 'errada-123456', 'new_password': 'NovaSenha-Segura-1'})[0], 403)
        self.assertEqual(self.call(o, '/api/auth/change-password', {'current_password': self.temp, 'new_password': 'curta'})[0], 400)
        self.assertEqual(self.call(o, '/api/auth/change-password', {'current_password': self.temp, 'new_password': 'NovaSenha-Segura-1'})[0], 200)
        self.assertEqual(self.call(o, '/api/state')[0], 200)
        fresh = build_opener(HTTPCookieProcessor(CookieJar()))
        self.assertEqual(self.call(fresh, '/api/auth/login', {'username': 'admin', 'password': self.temp})[0], 401)
        status, body = self.call(fresh, '/api/auth/login', {'username': 'admin', 'password': 'NovaSenha-Segura-1'})
        self.assertEqual(status, 200); self.assertFalse(body['must_change'])


if __name__ == '__main__':
    unittest.main()
