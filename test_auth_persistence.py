"""Somente SQLite temporário; não usa credenciais nem bancos externos."""
import hashlib
import http.client
import json
import multiprocessing
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import auth
import server


def login_worker(db, start, output):
    server.DB=Path(db); server.DATABASE_URL=''
    start.wait()
    results=[]
    for _ in range(8):
        with server.connect() as c:
            server.lock_bootstrap(c)
            results.append(auth.allow_login(c,1))
            c.commit()
    output.put(results)


class PersistentAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.saved={k:getattr(server,k,None) for k in ('DB','DATABASE_URL','DEMO','HOSTED','PORT')}
        server.DB=Path(self.tmp.name)/'isolado.sqlite3'; server.DATABASE_URL=''
        server.DEMO=False; server.HOSTED=False
        server.setup()
        server.initialize_admin('admin_teste','senha-para-teste-123')

    def tearDown(self):
        for k,v in self.saved.items():setattr(server,k,v)
        self.tmp.cleanup()

    def test_token_hash_reinicio_revogacao_e_expiracao(self):
        with server.connect() as c:
            server.lock_bootstrap(c); token=auth.new_session(c,1); c.commit()
        with server.connect() as c:
            row=c.execute('SELECT * FROM auth_sessions').fetchone()
            self.assertEqual(row['token_hash'],hashlib.sha256(token.encode()).hexdigest())
            self.assertNotIn(token,tuple(row))
            self.assertEqual(auth.session_user_id(c,token),1)
            self.assertIsNone(auth.session_user_id(c,token+'x'))
        # Outra conexão e estado em memória vazio simulam reinício do servidor.
        auth.SESSIONS.clear()
        with server.connect() as c:self.assertEqual(auth.session_user_id(c,token),1)
        with patch('auth.time.time',return_value=row['expires_at']):
            with server.connect() as c:self.assertIsNone(auth.session_user_id(c,token))
        with server.connect() as c:
            server.lock_bootstrap(c); auth.sign_out(c,token); c.commit()
        with server.connect() as c:self.assertIsNone(auth.session_user_id(c,token))

    def test_revogacao_de_usuario_e_rollback(self):
        with server.connect() as c:
            server.lock_bootstrap(c); a=auth.new_session(c,1); b=auth.new_session(c,1); c.commit()
        with self.assertRaises(RuntimeError):
            with server.connect() as c:
                server.lock_bootstrap(c); auth.revoke_user_sessions(c,1)
                raise RuntimeError('rollback')
        with server.connect() as c:self.assertEqual(auth.session_user_id(c,a),1)
        with server.connect() as c:
            server.lock_bootstrap(c); auth.revoke_user_sessions(c,1); c.commit()
        with server.connect() as c:
            self.assertIsNone(auth.session_user_id(c,a)); self.assertIsNone(auth.session_user_id(c,b))

    def test_limite_compartilhado_por_processos_e_recuperacao(self):
        ctx=multiprocessing.get_context('spawn'); event=ctx.Event(); out=ctx.Queue()
        procs=[ctx.Process(target=login_worker,args=(str(server.DB),event,out)) for _ in range(2)]
        for p in procs:p.start()
        event.set()
        result=[]
        for _ in procs:result.extend(out.get(timeout=30))
        for p in procs:
            p.join(30); self.assertEqual(p.exitcode,0)
        self.assertEqual(sum(result),auth.USER_LOGIN_LIMIT)
        with server.connect() as c:
            self.assertEqual(c.execute("SELECT attempts FROM auth_login_limits WHERE scope='global'").fetchone()['attempts'],16)
            start=c.execute("SELECT window_start FROM auth_login_limits WHERE scope='user:1'").fetchone()['window_start']
        with patch('auth.time.time',return_value=start+auth.LOGIN_WINDOW+1):
            with server.connect() as c:
                server.lock_bootstrap(c); self.assertTrue(auth.allow_login(c,1)); c.commit()

    def test_limite_global_para_nomes_desconhecidos(self):
        with server.connect() as c:
            server.lock_bootstrap(c)
            for _ in range(auth.GLOBAL_LOGIN_LIMIT):self.assertTrue(auth.allow_login(c,None))
            self.assertFalse(auth.allow_login(c,None)); c.commit()
        with server.connect() as c:
            rows=c.execute('SELECT scope,attempts FROM auth_login_limits').fetchall()
            self.assertEqual([(r['scope'],r['attempts']) for r in rows],[('global',auth.GLOBAL_LOGIN_LIMIT)])

    def test_limite_persiste_entre_conexoes_e_sucesso_nao_reinicia(self):
        for _ in range(auth.USER_LOGIN_LIMIT):
            with server.connect() as c:
                server.lock_bootstrap(c); self.assertTrue(auth.allow_login(c,1)); c.commit()
        auth.FAILED.clear()
        with server.connect() as c:
            server.lock_bootstrap(c); self.assertFalse(auth.allow_login(c,1)); c.commit()
        with server.connect() as c:
            row=c.execute("SELECT attempts FROM auth_login_limits WHERE scope='global'").fetchone()
            self.assertEqual(row['attempts'],auth.USER_LOGIN_LIMIT+1)

    def test_http_tentativas_em_dois_servidores_sem_confiar_no_proxy(self):
        servers=[ThreadingHTTPServer(('127.0.0.1',0),server.Handler) for _ in range(2)]
        threads=[threading.Thread(target=s.serve_forever,daemon=True) for s in servers]
        for t in threads:t.start()
        try:
            results=[]
            for i in range(auth.USER_LOGIN_LIMIT+1):
                c=http.client.HTTPConnection('127.0.0.1',servers[i%2].server_port,timeout=10)
                body=json.dumps({'username':'admin_teste','password':'senha-errada'})
                c.request('POST','/api/auth/login',body,{'Content-Type':'application/json','X-Forwarded-For':'192.0.2.'+str(i+1)})
                r=c.getresponse();results.append(r.status);r.read();c.close()
            self.assertEqual(results,[401]*auth.USER_LOGIN_LIMIT+[429])
        finally:
            for s in servers:s.shutdown();s.server_close()
            for t in threads:t.join()

    def test_http_restart_logout_e_revogacao_por_bloqueio(self):
        def launch():
            http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
            thread=threading.Thread(target=http.serve_forever,daemon=True); thread.start()
            return http,thread
        def call(instance,method,path,data=None,cookie=None):
            h=httpclient.HTTPConnection('127.0.0.1',instance.server_port,timeout=10)
            headers={}
            if cookie:headers['Cookie']=cookie
            body=None
            if data is not None:
                body=json.dumps(data); headers['Content-Type']='application/json'
            h.request(method,path,body,headers); resp=h.getresponse(); content=resp.read()
            result=(resp.status,dict(resp.getheaders()),json.loads(content)); h.close(); return result
        import http.client as httpclient
        one,t1=launch(); two,t2=launch()
        try:
            status,headers,_=call(one,'POST','/api/auth/login',{'username':'admin_teste','password':'senha-para-teste-123'})
            self.assertEqual(status,200); cookie=headers['Set-Cookie'].split(';')[0]
            one.shutdown();one.server_close();t1.join()
            self.assertEqual(call(two,'GET','/api/auth/status',cookie=cookie)[2]['user']['id'],1)
            self.assertEqual(call(two,'POST','/api/auth/logout',{},cookie)[0],200)
            self.assertIsNone(call(two,'GET','/api/auth/status',cookie=cookie)[2]['user'])
            status,headers,_=call(two,'POST','/api/auth/login',{'username':'admin_teste','password':'senha-para-teste-123'})
            admin=headers['Set-Cookie'].split(';')[0]
            status,_,created=call(two,'POST','/api/users',{'username':'atendente','password':'senha-outro-123','role':'Atendente'},admin)
            self.assertEqual(status,201)
            status,headers,_=call(two,'POST','/api/auth/login',{'username':'atendente','password':'senha-outro-123'})
            other=headers['Set-Cookie'].split(';')[0]
            self.assertEqual(call(two,'POST','/api/users/update',{'id':created['id'],'role':'Atendente','active':False},admin)[0],200)
            self.assertIsNone(call(two,'GET','/api/auth/status',cookie=other)[2]['user'])
            with server.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) AS n FROM auth_sessions WHERE user_id=?',(created['id'],)).fetchone()['n'],0)
        finally:
            two.shutdown();two.server_close();t2.join()
            if t1.is_alive():one.shutdown();one.server_close();t1.join()


if __name__=='__main__':unittest.main()
