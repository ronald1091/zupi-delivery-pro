"""Testes do conector WhatsApp com banco temporário e envio simulado (sem rede)."""
import hashlib
import hmac
import json
import secrets
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server
import whatsapp_connector

SECRET = secrets.token_hex(16)
VERIFY = 'verificacao-' + secrets.token_hex(6)
PHONE_ID = '123456789012345'
CLIENT = '5531999990000'


class FakeResponse:
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False


class WhatsAppConnectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        server.DB = Path(cls.tmp.name) / 'wa.sqlite3'; server.DEMO = True; server.DATABASE_URL = ''
        server.setup()
        server.WA = whatsapp_connector.config({'WHATSAPP_APP_SECRET': SECRET, 'WHATSAPP_VERIFY_TOKEN': VERIFY,
                                               'WHATSAPP_ACCESS_TOKEN': 'token-ficticio', 'WHATSAPP_PHONE_NUMBER_ID': PHONE_ID,
                                               'WHATSAPP_ALLOWED_SENDERS': '+55 (31) 99999-0000'})
        cls.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.PORT = cls.http.server_port
        cls.base = 'http://127.0.0.1:' + str(server.PORT)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True); cls.thread.start()
        cls.sent = []
        def opener(req, timeout=10):
            cls.sent.append(json.loads(req.data.decode('utf-8')))
            assert req.headers['Authorization'] == 'Bearer token-ficticio'
            return FakeResponse()
        cls.patcher = patch.object(whatsapp_connector.urllib.request, 'urlopen', opener); cls.patcher.start()
        cls.counter = 0

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop(); server.WA = whatsapp_connector.config({})
        cls.http.shutdown(); cls.http.server_close(); cls.thread.join(); cls.tmp.cleanup()

    def payload(self, answer, sender=CLIENT, phone_id=PHONE_ID, reply=False, wamid=None):
        type(self).counter += 1
        msg = {'from': sender, 'id': wamid or 'wamid.' + str(self.counter), 'timestamp': '1766140000', 'type': 'text', 'text': {'body': answer}}
        if reply:
            msg = {'from': sender, 'id': wamid or 'wamid.' + str(self.counter), 'timestamp': '1766140000', 'type': 'interactive',
                   'interactive': {'type': 'list_reply', 'list_reply': {'id': answer, 'title': answer}}}
        return {'object': 'whatsapp_business_account', 'entry': [{'id': 'WABA1', 'changes': [{'field': 'messages', 'value': {
            'messaging_product': 'whatsapp', 'metadata': {'display_phone_number': '15550000000', 'phone_number_id': phone_id}, 'messages': [msg]}}]}]}

    def post(self, body, secret=SECRET, signature=None):
        raw = json.dumps(body).encode()
        sig = signature or 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        req = Request(self.base + '/api/whatsapp/webhook', data=raw, headers={'Content-Type': 'application/json', 'X-Hub-Signature-256': sig})
        try:
            with urlopen(req) as r: return r.status
        except HTTPError as e: return e.code

    def say(self, answer, **kw):
        before = len(self.sent)
        self.assertEqual(self.post(self.payload(answer, **kw)), 200)
        return self.sent[before:]

    def test_subscription_verification(self):
        ok = urlopen(self.base + '/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=' + VERIFY + '&hub.challenge=987654')
        self.assertEqual(ok.read(), b'987654')
        with self.assertRaises(HTTPError) as e:
            urlopen(self.base + '/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=errado&hub.challenge=987654')
        self.assertEqual(e.exception.code, 403)

    def test_rejects_unsigned_or_forged_notifications(self):
        before = len(self.sent)
        self.assertEqual(self.post(self.payload('oi'), signature='sha256=' + '0' * 64), 401)
        self.assertEqual(self.post(self.payload('oi'), secret='outro-segredo'), 401)
        self.assertEqual(len(self.sent), before)

    def test_ignores_other_senders_and_other_numbers(self):
        self.assertEqual(self.say('oi', sender='5511988887777'), [])
        self.assertEqual(self.say('oi', phone_id='999'), [])

    def test_full_guided_order_and_duplicate_delivery(self):
        with server.LOCK, server.connect() as c:
            c.execute('DELETE FROM wa_sessions')
            before_orders = c.execute('SELECT COUNT(*) AS n FROM orders').fetchone()['n']
        first = self.say('oi')
        self.assertIn('qual é o seu nome', first[0]['text']['body'])
        self.say('Cliente Fictício')
        sizes = self.say('Rua Fictícia, 100')
        self.assertEqual(sizes[0]['type'], 'interactive')
        self.say('1')  # número da opção também é aceito
        self.say('Banana', reply=True)
        self.say('__next__', reply=True)
        self.say('__next__', reply=True)
        self.say('__no__', reply=True)
        summary = self.say('PIX', reply=True)
        self.assertIn('Total:', summary[0]['interactive']['body']['text'])
        done = self.say('__confirm__', reply=True, wamid='wamid.confirmacao')
        self.assertIn('recebido', done[0]['text']['body'])
        # A Meta pode reenviar a mesma notificação: não cria outro pedido nem responde de novo.
        self.assertEqual(self.say('__confirm__', reply=True, wamid='wamid.confirmacao'), [])
        with server.LOCK, server.connect() as c:
            rows = c.execute("SELECT data FROM orders WHERE request_id LIKE 'whatsapp:%'").fetchall()
            self.assertEqual(c.execute('SELECT COUNT(*) AS n FROM orders').fetchone()['n'], before_orders + 1)
        order = json.loads(rows[-1]['data'])
        self.assertEqual(order['source'], 'WhatsApp'); self.assertEqual(order['phone'], CLIENT)
        self.assertEqual(order['items'][0]['complements'], ['Banana'])

    def test_invalid_answer_repeats_question(self):
        with server.LOCK, server.connect() as c: c.execute('DELETE FROM wa_sessions')
        self.say('oi'); self.say('Cliente'); self.say('Rua X')
        retry = self.say('tamanho que não existe')
        body = retry[0]['interactive']['body']['text'] if retry[0]['type'] == 'interactive' else retry[0]['text']['body']
        self.assertIn('Escolha um tamanho', body)
        cancel = self.say('cancelar')
        self.assertIn('cancelado', cancel[0]['text']['body'])

    def test_disabled_without_configuration(self):
        cfg = whatsapp_connector.config({'WHATSAPP_APP_SECRET': 'x'})
        self.assertFalse(cfg['enabled'])
        self.assertIsNone(whatsapp_connector.verify_subscription({'hub.mode': ['subscribe'], 'hub.verify_token': [''], 'hub.challenge': ['1']}, cfg))

    def test_send_failure_is_recorded_without_token(self):
        def failing(req, timeout=10): raise OSError('rede indisponível')
        with server.LOCK, server.connect() as c:
            c.execute("INSERT INTO wa_outbox(recipient,payload,created_at,sent_at,attempts,last_error) VALUES(?,?,?,?,?,?)",
                      (CLIENT, json.dumps({'messaging_product': 'whatsapp', 'to': '+' + CLIENT, 'type': 'text', 'text': {'body': 'x'}}), server.now(), None, 0, None))
        with patch.object(whatsapp_connector.urllib.request, 'urlopen', failing):
            whatsapp_connector.flush_outbox(server.connect, server.WA, server.now(), server.LOCK)
        with server.LOCK, server.connect() as c:
            row = c.execute('SELECT * FROM wa_outbox ORDER BY id DESC LIMIT 1').fetchone()
        self.assertIsNone(row['sent_at']); self.assertEqual(row['attempts'], 1)
        self.assertNotIn('token-ficticio', row['last_error'] or '')
        whatsapp_connector.flush_outbox(server.connect, server.WA, server.now(), server.LOCK)  # reenvia com sucesso


if __name__ == '__main__':
    unittest.main()
