#!/usr/bin/env python3
"""Teste HTTP isolado do PostgreSQL. Não remove o esquema nem os dados fictícios.

python test_neon_integration.py --unit   # não lê a URL nem conecta
python test_neon_integration.py --run    # requer ZUPI_TEST_DATABASE_URL no ambiente

Cada execução real cria um esquema único. Não use contra banco com dados reais.
A conexão vem exclusivamente de ZUPI_TEST_DATABASE_URL; não inclua a URL no comando.
"""
import json
import os
import secrets
import sys
import threading
import unittest
import uuid
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qsl, unquote, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

HOSTS = {'ep-delicate-recipe-b61043jz.c-2.sa-east-1.aws.neon.tech',
         'ep-delicate-recipe-b61043jz-pooler.c-2.sa-east-1.aws.neon.tech'}
DATABASE = 'zupi_teste'


class SafetyError(Exception):
    pass


def validate_url(value):
    """Extrai parâmetros permitidos sem revelar a URL em mensagens de erro."""
    try:
        if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise SafetyError()
        u = urlsplit(value)
        if (u.scheme not in ('postgres', 'postgresql') or u.fragment or
                u.hostname not in HOSTS or u.path != '/' + DATABASE or
                u.port not in (None, 5432) or not u.username or not u.password):
            raise SafetyError()
        # Host na autoridade precisa ser literal; não aceita listas, hostaddr ou atalhos.
        if u.netloc.rsplit('@', 1)[-1] not in {u.hostname, u.hostname + ':5432'}:
            raise SafetyError()
        pairs = parse_qsl(u.query, keep_blank_values=True, strict_parsing=True)
        if len({k for k, _ in pairs}) != len(pairs):
            raise SafetyError()
        query = dict(pairs)
        if set(query) - {'sslmode', 'channel_binding'}:
            raise SafetyError()
        if query.get('sslmode') not in ('require', 'verify-ca', 'verify-full'):
            raise SafetyError()
        if 'channel_binding' in query and query['channel_binding'] not in ('disable', 'prefer', 'require'):
            raise SafetyError()
        user, password = unquote(u.username), unquote(u.password)
        if not user or not password or '\x00' in user or '\x00' in password:
            raise SafetyError()
        params = {'host': u.hostname, 'port': 5432, 'dbname': DATABASE,
                  'user': user, 'password': password, 'sslmode': query['sslmode'],
                  'gssencmode': 'disable', 'connect_timeout': 15}
        if 'channel_binding' in query:
            params['channel_binding'] = query['channel_binding']
        return params
    except (ValueError, UnicodeError, SafetyError):
        raise SafetyError('Destino ou parâmetros da URL não permitidos.') from None


def diagnose_url(value):
    """Mostra somente verificações de segurança, nunca a credencial ou a URL."""
    checks = {'URL presente': bool(value), 'Formato de URL PostgreSQL': False,
              'Sem comando psql ao redor': False, 'Servidor permitido': False,
              'Banco zupi_teste': False, 'Porta permitida': False,
              'Usuário e senha presentes': False, 'TLS exigido': False,
              'Parâmetros permitidos': False, 'Sem variáveis PG* adicionais':
              not any(key.upper().startswith('PG') for key in os.environ)}
    try:
        if isinstance(value, str):
            u = urlsplit(value)
            checks['Formato de URL PostgreSQL'] = u.scheme in ('postgres', 'postgresql')
            checks['Sem comando psql ao redor'] = not value.strip().lower().startswith('psql ')
            checks['Servidor permitido'] = u.hostname in HOSTS
            checks['Banco zupi_teste'] = u.path == '/' + DATABASE
            checks['Porta permitida'] = u.port in (None, 5432)
            checks['Usuário e senha presentes'] = bool(u.username and u.password)
            pairs = parse_qsl(u.query, keep_blank_values=True, strict_parsing=True)
            query = dict(pairs)
            checks['TLS exigido'] = query.get('sslmode') in ('require', 'verify-ca', 'verify-full')
            checks['Parâmetros permitidos'] = (len(query) == len(pairs) and
                not set(query) - {'sslmode', 'channel_binding'} and
                ('channel_binding' not in query or query['channel_binding'] in ('disable', 'prefer', 'require')) and
                not u.fragment)
    except (ValueError, UnicodeError):
        pass
    return checks


def check_pg_environment():
    # Libpq aceita variáveis de ambiente que poderiam mudar o destino ou search_path.
    if any(key.upper().startswith('PG') for key in os.environ):
        raise SafetyError('Remova variáveis PG* do ambiente antes do teste.')


def verified_tls_params(params):
    """Exige verificação do certificado e do host usando uma lista de CAs confiáveis."""
    import certifi
    return {**params, 'sslmode': 'verify-full', 'sslrootcert': certifi.where()}


def run_integration():
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    import server

    check_pg_environment()
    params = validate_url(os.environ.get('ZUPI_TEST_DATABASE_URL', ''))
    # Mesmo se a URL disser require, verificar o certificado e o hostname.
    params = verified_tls_params(params)
    schema = 'zupi_it_' + uuid.uuid4().hex
    print('Destino validado. Criando esquema fictício isolado...', flush=True)
    # Cria somente um novo esquema aleatório, sem reaproveitar nem excluir esquemas.
    with psycopg.connect(**params) as conn:
        row = conn.execute('SELECT current_database()').fetchone()
        if not row or row[0] != DATABASE:
            raise SafetyError('O banco conectado não corresponde ao destino permitido.')
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
    print('Esquema criado: ' + schema + ' (não será removido).', flush=True)

    class ScopedConnection(server.PgConnection):
        def __init__(self):
            self.conn = psycopg.connect(**params, row_factory=dict_row,
                                        options='-c search_path=' + schema)
            try:
                row = self.conn.execute('SELECT current_database() AS db, current_schema() AS schema').fetchone()
                if not row or row['db'] != DATABASE or row['schema'] != schema:
                    raise SafetyError('Isolamento do esquema não confirmado.')
            except Exception:
                self.conn.close()
                raise

    # Isolamento de cada conexão, sem alterar os arquivos da aplicação.
    server.DATABASE_URL = 'postgresql-test-isolated'
    server.DEMO = False
    server.connect = ScopedConnection
    server.setup()
    class QuietHTTPServer(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            # A exceção bruta pode carregar detalhes da conexão.
            print('Falha interna no servidor HTTP de teste; detalhes omitidos.', file=sys.stderr)

    http = QuietHTTPServer(('127.0.0.1', 0), server.Handler)
    server.PORT = http.server_port
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = 'http://127.0.0.1:' + str(http.server_port)
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    anonymous = build_opener(HTTPCookieProcessor(CookieJar()))

    def call(path, data=None, *, client=opener, headers=None):
        request_headers = {'Content-Type': 'application/json'} if data is not None else {}
        request_headers.update(headers or {})
        request = Request(base + path, data=json.dumps(data).encode() if data is not None else None,
                          headers=request_headers)
        try:
            response = client.open(request, timeout=45)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def expect(condition, phase):
        if not condition:
            raise SafetyError('Falha na etapa: ' + phase + '.')

    try:
        print('Testando bootstrap, autenticação e configurações...', flush=True)
        status, body = call('/api/auth/status', client=anonymous)
        expect(status == 200 and body.get('setup_required') is True, 'esquema vazio')
        expect(call('/api/state', client=anonymous)[0] == 401, 'acesso anônimo')
        password = secrets.token_urlsafe(24)
        credentials = {'username': 'admin_teste', 'password': password}
        status, body = call('/api/auth/bootstrap', credentials)
        expect(status == 201 and body.get('user', {}).get('role') == 'Administrador', 'bootstrap')
        expect(call('/api/auth/bootstrap', credentials, client=anonymous)[0] == 403, 'bootstrap repetido')
        expect(call('/api/auth/login', {'username': 'admin_teste', 'password': 'incorreta'}, client=anonymous)[0] == 401, 'senha incorreta')
        expect(call('/api/auth/login', credentials, client=anonymous)[0] == 200, 'login')
        status, state = call('/api/state')
        expect(status == 200, 'estado inicial')
        settings = state['settings']
        settings.update({'business': 'Loja fictícia', 'prices': {s: 1200 for s in server.SIZES},
                         'extra_prices': {s: 300 for s in server.EXTRAS}})
        expect(call('/api/settings', settings)[0] == 200, 'salvar configurações')
        status, state = call('/api/state')
        expect(status == 200 and state['settings']['business'] == 'Loja fictícia', 'reler configurações')
        user_id = state['user']['id']

        print('Testando pedido, reenvio e conflitos...', flush=True)
        order = {'customer': 'Cliente fictício', 'phone': '11999999999', 'address': 'Rua fictícia, 1',
                 'payment': 'PIX', 'notes': '', 'delivery': 500, 'discount': 0,
                 'items': [{'size': '300 ml', 'qty': 1, 'complements': [], 'extras': [], 'notes': ''}]}
        payload = {'request_id': 'pedido-ficticio', 'initiator_id': user_id,
                   'pricing_version': state['pricing_version'], 'order': order}
        status, created = call('/api/orders', payload)
        expect(status == 201 and created.get('total') == 1700, 'criação do pedido')
        status, repeated = call('/api/orders', payload)
        expect(status == 200 and repeated.get('id') == created.get('id'), 'reenvio do pedido')
        changed = {**payload, 'order': {**order, 'customer': 'Outro cliente fictício'}}
        expect(call('/api/orders', changed)[0] == 409, 'conflito de pedido')
        status, state = call('/api/state')
        expect(status == 200 and sum(x['id'] == created['id'] for x in state['orders']) == 1, 'unicidade do pedido')

        print('Testando financeiro e bloqueio de caixa...', flush=True)
        entry = {'event_date': '2026-12-18', 'category': 'Despesa', 'amount': 1350,
                 'status': 'PENDENTE', 'method': 'PIX', 'description': 'Despesa fictícia'}
        finance = {'request_id': 'financeiro-ficticio', 'initiator_id': user_id, 'entry': entry}
        status, created = call('/api/finance/entries', finance)
        expect(status == 201, 'criação financeira')
        status, repeated = call('/api/finance/entries', finance)
        expect(status == 200 and repeated.get('id') == created.get('id'), 'reenvio financeiro')
        expect(call('/api/finance/entries', {**finance, 'entry': {**entry, 'amount': 100}})[0] == 409, 'conflito financeiro')
        status, settled = call('/api/finance/settle', {'id': created['id']})
        expect(status == 200 and settled.get('status') == 'PAGO', 'quitação financeira')
        status, result = call('/api/finance')
        expect(status == 200 and sum(x['id'] == created['id'] for x in result['entries']) == 1, 'unicidade financeira')
        for path in ('/api/cash', '/api/cash/shift?id=1'):
            expect(call(path)[0] == 503, 'bloqueio de consulta de caixa')
        for path in ('/api/cash/open', '/api/cash/movement', '/api/cash/reverse', '/api/cash/close'):
            expect(call(path, {'initiator_id': user_id})[0] == 503, 'bloqueio de operação de caixa')
        with ScopedConnection() as db:
            expect(db.execute('SELECT count(*) AS n FROM cash_shifts').fetchone()['n'] == 0, 'caixa sem alterações')

        print('Testando falhas seguras...', flush=True)
        expect(call('/api/settings', settings, headers={'Origin': 'https://origem-invalida.example'})[0] == 403, 'origem não autorizada')
        secret_marker = 'MARCADOR_FALHA_FICTICIA_NAO_EXIBIR'
        with patch.object(server, 'connect', side_effect=server.PostgreSQLError(secret_marker)):
            for path, data in (('/api/auth/status', None), ('/api/orders', payload)):
                status, result = call(path, data)
                expect(status == 503 and secret_marker not in json.dumps(result) and 'error' in result, 'falha segura do banco')
        print('Testes HTTP concluídos com sucesso no esquema fictício.', flush=True)
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


class ValidationTests(unittest.TestCase):
    def test_tls_verifies_host_with_ca_bundle(self):
        with patch('certifi.where', return_value='trusted-ca-bundle'):
            original = {'host': 'test', 'sslmode': 'require'}
            secure = verified_tls_params(original)
            self.assertEqual(secure['sslmode'], 'verify-full')
            self.assertEqual(secure['sslrootcert'], 'trusted-ca-bundle')
            self.assertEqual(original['sslmode'], 'require')

    def test_allowed_hosts_and_tls(self):
        for host in HOSTS:
            for mode in ('require', 'verify-ca', 'verify-full'):
                value = 'postgresql://fake:fake@' + host + '/zupi_teste?sslmode=' + mode
                params = validate_url(value)
                self.assertEqual(params['host'], host)
                self.assertEqual(params['sslmode'], mode)
                self.assertEqual(params['gssencmode'], 'disable')

    def test_reject_unsafe_destinations_and_options(self):
        base = 'postgresql://fake:fake@' + next(iter(HOSTS))
        bad = [base + '/outro?sslmode=require', base + '/zupi_teste',
               base + '/zupi_teste?sslmode=prefer', base + '/zupi_teste?sslmode=disable',
               base + '/zupi_teste?sslmode=require&options=-csearch_path%3Dpublic',
               base + '/zupi_teste?sslmode=require&hostaddr=127.0.0.1',
               base + '/zupi_teste?sslmode=require&sslmode=disable',
               base + '/zupi_teste?sslmode=require&service=other',
               base + ':9999/zupi_teste?sslmode=require',
               'postgresql://fake:fake@attacker.invalid/zupi_teste?sslmode=require',
               'postgresql://fake:fake@' + next(iter(HOSTS)) + ',attacker.invalid/zupi_teste?sslmode=require']
        for value in bad:
            with self.subTest(case=bad.index(value)):
                with self.assertRaises(SafetyError):
                    validate_url(value)

    def test_reject_environment_overrides(self):
        with patch.dict(os.environ, {'PGHOSTADDR': '127.0.0.1'}, clear=True):
            with self.assertRaises(SafetyError):
                check_pg_environment()
        with patch.dict(os.environ, {}, clear=True):
            check_pg_environment()

    def test_diagnostic_reveals_only_checks(self):
        value = 'postgresql://fake:sensitive-marker@' + next(iter(HOSTS)) + '/zupi_teste?sslmode=require'
        result = diagnose_url(value)
        self.assertTrue(result['Servidor permitido'])
        self.assertTrue(result['Banco zupi_teste'])
        self.assertTrue(result['TLS exigido'])
        self.assertNotIn('sensitive-marker', repr(result))
        self.assertFalse(diagnose_url("psql '" + value + "'")['Formato de URL PostgreSQL'])

    def test_exception_never_includes_input(self):
        with self.assertRaises(SafetyError) as caught:
            validate_url('postgresql://fake:sensitive-marker@invalid/zupi_teste?sslmode=require')
        self.assertNotIn('sensitive-marker', str(caught.exception))


if __name__ == '__main__':
    if sys.argv[1:] == ['--unit']:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif sys.argv[1:] == ['--diagnose']:
        checks = diagnose_url(os.environ.get('ZUPI_TEST_DATABASE_URL', ''))
        for name, ok in checks.items():
            print(name + ': ' + ('OK' if ok else 'NAO'))
    elif sys.argv[1:] == ['--run']:
        try:
            run_integration()
        except SafetyError as exc:
            # Mensagens de SafetyError são fixas, sem dados da URL ou de respostas.
            print('Teste interrompido: ' + str(exc), file=sys.stderr)
            sys.exit(1)
        except Exception:
            # Erros do libpq podem conter dados sensíveis; não imprimimos exceções ou traceback.
            print('Teste interrompido. Consulte a última etapa exibida; detalhes da conexão foram omitidos.', file=sys.stderr)
            sys.exit(1)
    else:
        print('Use --unit (sem conexão) ou --run (integração no banco permitido).')
        sys.exit(2)
