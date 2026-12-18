"""Testes locais da fase 1; executam em banco temporário isolado."""
import json
import hashlib
import os
import sqlite3
import tempfile
import threading
import secrets
import socket
from http.cookiejar import CookieJar
from contextlib import closing
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen, build_opener, HTTPCookieProcessor
from pathlib import Path
import server

class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        server.DB=Path(cls.tmp.name)/'teste.sqlite3'; server.DEMO=True; server.DATABASE_URL=''
        server.setup()
        cls.http=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        server.PORT=cls.http.server_port
        cls.base='http://127.0.0.1:'+str(server.PORT)
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True); cls.thread.start()
        cls.opener=build_opener(HTTPCookieProcessor(CookieJar()))
        payload=json.dumps({'username':'admin_teste','password':secrets.token_urlsafe(20)}).encode()
        req=Request(cls.base+'/api/auth/bootstrap',data=payload,headers={'Content-Type':'application/json'})
        with cls.opener.open(req) as r: assert r.status==201
    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown(); cls.http.server_close(); cls.thread.join(); cls.tmp.cleanup()
    def call(self,path,data=None):
        if path=='/api/orders' and data is not None and 'pricing_version' not in data:
            data={**data,'pricing_version':self.call('/api/state')[1]['pricing_version']}
        if path.startswith('/api/cash/') and data is not None and 'initiator_id' not in data:
            data={**data,'initiator_id':self.call('/api/state')[1]['user']['id']}
        req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'} if data is not None else {})
        try:
            with self.opener.open(req) as r: return r.status,json.load(r)
        except HTTPError as e: return e.code,json.load(e)
    def test_bootstrap_lock_serializes_independent_sqlite_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'bootstrap.sqlite3'
            with closing(sqlite3.connect(db)) as c:
                c.execute('CREATE TABLE admins (name TEXT NOT NULL)'); c.commit()
            barrier=threading.Barrier(2); outcomes=[]; failures=[]
            def worker(name):
                try:
                    with closing(sqlite3.connect(db,timeout=5)) as c:
                        barrier.wait(timeout=5)
                        server.lock_bootstrap(c)
                        if not c.execute('SELECT 1 FROM admins LIMIT 1').fetchone():
                            c.execute('INSERT INTO admins(name) VALUES(?)',(name,))
                            outcomes.append('created')
                        else:outcomes.append('blocked')
                        c.commit()
                except Exception as e:failures.append(e)
            threads=[threading.Thread(target=worker,args=(str(i),)) for i in range(2)]
            for thread in threads:thread.start()
            for thread in threads:thread.join(10)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertEqual(failures,[])
            self.assertCountEqual(outcomes,['created','blocked'])
            with closing(sqlite3.connect(db)) as c:self.assertEqual(c.execute('SELECT count(*) FROM admins').fetchone()[0],1)

    def test_postgres_bootstrap_uses_transaction_advisory_lock(self):
        class ConnectionSpy:
            def __init__(self):self.calls=[]
            def execute(self,sql,args):self.calls.append((sql,args))
        c=ConnectionSpy()
        with patch.object(server,'DATABASE_URL','postgresql://test-only'):
            server.lock_bootstrap(c)
        self.assertEqual(c.calls,[('SELECT pg_advisory_xact_lock(?)',(5904072361901,))])

    def test_database_errors_return_safe_json_for_get_and_post(self):
        for error_type in (sqlite3.OperationalError, server.PostgreSQLError):
            with self.subTest(error_type=error_type.__name__), patch.object(server,'connect',side_effect=error_type('detalhe sensível fictício')):
                for path,payload in (('/api/auth/status',None),('/api/menu/orders',{})):
                    code,body=self.call(path,payload)
                    self.assertEqual(code,503)
                    self.assertIn('Falha no banco',body['error'])
                    self.assertNotIn('sensível',body['error'])
                    if payload is not None:self.assertIn('histórico',body['error'])

    def test_database_error_after_response_does_not_send_second_response(self):
        original_connect=server.connect
        class FailAfterClose:
            def __enter__(self):
                self.db=original_connect()
                return self.db.__enter__()
            def __exit__(self,typ,value,tb):
                self.db.__exit__(typ,value,tb)
                raise server.PostgreSQLError('falha simulada no encerramento')
        with patch.object(server,'connect',side_effect=FailAfterClose):
            with socket.create_connection(('127.0.0.1',server.PORT),timeout=5) as sock:
                sock.sendall(b'GET /api/auth/status HTTP/1.0\r\nHost: localhost\r\n\r\n')
                parts=[]
                while True:
                    block=sock.recv(65536)
                    if not block:break
                    parts.append(block)
        response=b''.join(parts)
        self.assertEqual(response.count(b'HTTP/1.0 '),1)
        self.assertIn(b'HTTP/1.0 200',response)
        self.assertNotIn(b'falha simulada',response)

    def test_order_lifecycle_and_idempotency(self):
        order={'customer':'Teste','phone':'11999999999','address':'Rua teste, 10','payment':'PIX','notes':'Sem sacola','delivery':500,'discount':200,'items':[{'size':'500 ml','qty':2,'complements':['Banana','Granola'],'extras':['Nutella'],'notes':'Sem colher'}]}
        data={'request_id':'teste-lifecycle-unico','order':order}
        code,o=self.call('/api/orders',data); self.assertEqual(code,201); self.assertEqual(o['subtotal'],4200); self.assertEqual(o['total'],4500); self.assertEqual(o['status'],'RECEBIDOS')
        code,again=self.call('/api/orders',data); self.assertEqual(code,200); self.assertEqual(o['id'],again['id'])
        changed={**data,'order':{**order,'customer':'Outro'}}
        self.assertEqual(self.call('/api/orders',changed)[0],409)
        expected='RECEBIDOS'
        for status in ['CONFIRMADOS','EM PRODUÇÃO','PRONTOS','COM MOTOBOY','ENTREGUES']:
            code,updated=self.call('/api/status',{'id':o['id'],'status':status,'expected_status':expected}); self.assertEqual(code,200);expected=status
        self.assertEqual(self.call('/api/status',{'id':o['id'],'status':'CANCELADOS','expected_status':'ENTREGUES'})[0],400)
        _,state=self.call('/api/state'); saved=next(x for x in state['orders'] if x['id']==o['id']); self.assertEqual(saved['total'],4500); self.assertEqual(saved['status'],'ENTREGUES');self.assertEqual(len(saved['history']),6)
    def test_pending_replay_after_uncertain_result_requires_initiator(self):
        uid=self.call('/api/state')[1]['user']['id']
        order={'customer':'Teste pendência','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        requests=[('/api/orders',{'request_id':'pending-manual-unique','initiator_id':uid,'order':order}),('/api/finance/entries',{'request_id':'pending-finance-unique','initiator_id':uid,'entry':{'event_date':'2026-12-18','category':'Despesa','amount':1100,'status':'PENDENTE','method':'PIX','description':'Despesa fictícia'}})]
        for path,data in requests:
            code,first=self.call(path,data);self.assertEqual(code,201)
            self.assertEqual(self.call(path,{**data,'initiator_id':uid+10000})[0],403)
            self.assertEqual(self.call(path,{**data,'initiator_id':True})[0],403)
            code,replay=self.call(path,data);self.assertEqual(code,200);self.assertEqual(first['id'],replay['id'])
        self.assertEqual(len([x for x in self.call('/api/state')[1]['orders'] if x['customer']=='Teste pendência']),1)
        self.assertEqual(len([x for x in self.call('/api/finance')[1]['entries'] if x['description']=='Despesa fictícia']),1)

    def test_response_error_after_commit_replays_without_duplication(self):
        version=self.call('/api/state')[1]['pricing_version']
        order={'customer':'Falha pós-commit','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        payload={'request_id':'erro-de-resposta-apos-commit','pricing_version':version,'order':order}
        with patch.object(server,'order_out',side_effect=ValueError('Falha de resposta fictícia')):
            self.assertEqual(self.call('/api/orders',payload)[0],400)
        status,order_out=self.call('/api/orders',payload);self.assertEqual(status,200)
        self.assertEqual(len([x for x in self.call('/api/state')[1]['orders'] if x['id']==order_out['id']]),1)
        finance={'request_id':'finance-erro-pos-commit','entry':{'event_date':'2026-12-18','category':'Despesa','amount':1300,'status':'PENDENTE','method':'PIX','description':'Erro após commit'}}
        with patch.object(server,'finance_out',side_effect=ValueError('Falha de resposta fictícia')):
            self.assertEqual(self.call('/api/finance/entries',finance)[0],400)
        status,entry=self.call('/api/finance/entries',finance);self.assertEqual(status,200)
        self.assertEqual(len([x for x in self.call('/api/finance')[1]['entries'] if x['id']==entry['id']]),1)

    def test_json_body_and_request_namespaces(self):
        for invalid in [[],None,3,'texto']:
            req=Request(self.base+'/api/menu/orders',data=json.dumps(invalid).encode(),headers={'Content-Type':'application/json'})
            with self.assertRaises(HTTPError) as err:self.opener.open(req)
            self.assertEqual(err.exception.code,400);self.assertIn('objeto JSON',json.load(err.exception)['error'])
        raw={'customer':'Teste namespace','phone':'11999999999','address':'Rua teste','payment':'PIX','notes':'','items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        manual={'request_id':'menu:espaco-reservado','order':{**raw,'delivery':0,'discount':0}}
        self.assertEqual(self.call('/api/orders',manual)[0],409)
        self.assertEqual(self.call('/api/orders',{**manual,'request_id':'guided-demo:espaco-reservado'})[0],409)
        view=self.call('/api/menu')[1];payload={'request_id':'espaco-reservado','catalog_version':view['version'],'order':raw}
        code,created=self.call('/api/menu/orders',payload);self.assertEqual(code,201)
        self.assertEqual(self.call('/api/menu/orders',payload)[1]['id'],created['id'])
        self.assertEqual(self.call('/api/orders',manual)[0],409)
        digest=hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with server.LOCK,server.connect() as c:
            obj=server.validate_order({**raw,'delivery':0,'discount':0},server.get_settings(c));t=server.now()
            c.execute('INSERT INTO orders(request_id,request_hash,created_at,updated_at,status,data) VALUES(?,?,?,?,?,?)',('menu:legado-reservado',digest,t,t,'RECEBIDOS',json.dumps(obj,ensure_ascii=False)));c.commit()
        self.assertEqual(self.call('/api/menu/orders',{**payload,'request_id':'legado-reservado'})[0],409)

    def test_validation_and_cancellation(self):
        order={'customer':'Teste 2','phone':'123','address':'Rua 2','payment':'Dinheiro','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':['Banana','Granola','Morango','Paçoca'],'extras':[]}]}
        code,_=self.call('/api/orders',{'request_id':'limite','order':order}); self.assertEqual(code,400)
        order['items'][0]['complements']=['Banana']
        code,o=self.call('/api/orders',{'request_id':'cancelado','order':order}); self.assertEqual(code,201)
        code,cancel=self.call('/api/status',{'id':o['id'],'status':'CANCELADOS','expected_status':'RECEBIDOS'}); self.assertEqual(code,200)
        saved=next(x for x in self.call('/api/state')[1]['orders'] if x['id']==o['id']);self.assertEqual(len(saved['history']),2)
        self.assertEqual(self.call('/api/status',{'id':o['id'],'status':'RECEBIDOS','expected_status':'CANCELADOS'})[0],400)
    def test_future_reference_constraints(self):
        order={'customer':'Teste ref','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        code,o=self.call('/api/orders',{'request_id':'test-ref','order':order}); self.assertEqual(code,201)
        with server.connect() as c:
            c.execute('INSERT INTO integration_order_refs(provider,merchant_ref,external_order_id,order_id,created_at) VALUES(?,?,?,?,?)',('ifood','loja-demo','pedido-demo',o['id'],server.now()))
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute('INSERT INTO integration_order_refs(provider,merchant_ref,external_order_id,order_id,created_at) VALUES(?,?,?,?,?)',('ifood','loja-demo','pedido-demo',o['id'],server.now()))
            c.execute('INSERT INTO integration_event_refs(provider,merchant_ref,external_event_id,received_at) VALUES(?,?,?,?)',('aiqfome','loja-demo','evento-demo',server.now()))
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute('INSERT INTO integration_event_refs(provider,merchant_ref,external_event_id,received_at) VALUES(?,?,?,?)',('aiqfome','loja-demo','evento-demo',server.now()))
            c.execute('INSERT INTO integration_order_refs(provider,merchant_ref,external_order_id,order_id,created_at) VALUES(?,?,?,?,?)',('ifood','outra-loja','pedido-demo',o['id'],server.now()))

    def test_demo_guided_order_and_duplicate_event(self):
        code,started=self.call('/api/demo-guided/start',{'phone':'11999999999','delivery':500});self.assertEqual(code,201)
        sid=started['session_id']
        steps=['Cliente demonstrativo','Rua teste 123','500 ml','Banana','__next__','Nutella','__next__','__no__','PIX','__confirm__']
        last=None
        for i,answer in enumerate(steps):
            payload={'session_id':sid,'event_id':'evt-'+str(i),'answer':answer}
            code,last=self.call('/api/demo-guided/step',payload);self.assertEqual(code,200,last)
            code,repeated=self.call('/api/demo-guided/step',payload);self.assertEqual(code,200);self.assertEqual(last,repeated)
        self.assertEqual(last['result']['stage'],'confirmed');self.assertEqual(last['result']['quote']['total'],2600)
        oid=last['result']['order_id'];state=self.call('/api/state')[1]
        self.assertEqual(len([x for x in state['orders'] if x['id']==oid]),1)
        code,_=self.call('/api/demo-guided/step',{'session_id':sid,'event_id':'evt-9','answer':'diferente'});self.assertEqual(code,409)
        code,_=self.call('/api/demo-guided/step',{'session_id':sid,'event_id':'evt-novo','answer':'__confirm__'});self.assertEqual(code,400)
        state=self.call('/api/state')[1];self.assertEqual(len([x for x in state['orders'] if x['id']==oid]),1)

    def test_simulator_blocked_outside_demo(self):
        try:
            server.DEMO=False
            code,_=self.call('/api/demo-guided/start',{'phone':'11999999999','delivery':500})
            self.assertEqual(code,404)
            code,_=self.call('/api/demo-guided/step',{'session_id':'test','event_id':'test','answer':'test'})
            self.assertEqual(code,404)
        finally: server.DEMO=True

    def test_integration_settings_are_not_a_connection(self):
        refs={'ifood_store_id':'11111111-2222-4333-8444-555555555555','aiqfome_store_id':'123456','whatsapp_phone':'(11) 99999-9999'}
        code,saved=self.call('/api/integration-settings',refs);self.assertEqual(code,200)
        self.assertEqual(saved['whatsapp_phone'],'5511999999999')
        self.assertEqual(self.call('/api/state')[1]['integration_settings'],saved)
        server.setup();self.assertEqual(self.call('/api/state')[1]['integration_settings'],saved)
        invalid={**refs,'ifood_store_id':'nao-e-um-uuid'}
        self.assertEqual(self.call('/api/integration-settings',invalid)[0],400)
        invalid={**refs,'aiqfome_store_id':'ABC'}
        self.assertEqual(self.call('/api/integration-settings',invalid)[0],400)
        self.assertEqual(self.call('/api/state')[1]['integration_settings'],saved)

    def test_local_public_menu_order(self):
        code,menu=self.call('/api/menu');self.assertEqual(code,200);self.assertTrue(menu['open']);self.assertNotIn('orders',menu)
        payload={'request_id':'menu-teste-id','catalog_version':menu['version'],'order':{'customer':'Cliente demonstração','phone':'11999999999','address':'Rua fictícia','payment':'PIX','notes':'','delivery':0,'discount':999999,'items':[{'size':'500 ml','qty':1,'complements':['Banana'],'extras':['Nutella'],'notes':''}]}}
        code,order=self.call('/api/menu/orders',payload);self.assertEqual(code,201);self.assertEqual(order['total'],2600);self.assertNotIn('phone',order)
        self.assertEqual(self.call('/api/menu/orders',payload)[1]['id'],order['id'])
        changed={**payload,'order':{**payload['order'],'customer':'Outra pessoa'}}
        self.assertEqual(self.call('/api/menu/orders',changed)[0],409)
        s=self.call('/api/state')[1];found=next(x for x in s['orders'] if x['id']==order['id']);self.assertEqual(found['source'],'Cardápio por link');self.assertEqual(found['discount'],0)
        stale={**payload,'request_id':'menu-stale','catalog_version':'versao-incorreta'};self.assertEqual(self.call('/api/menu/orders',stale)[0],409)
        before=self.call('/api/state')[1]['menu_settings'];self.assertEqual(self.call('/api/menu-settings',{**before,'open':False})[0],200)
        self.assertEqual(self.call('/api/menu/orders',{**payload,'request_id':'menu-fechado'})[0],400)
        self.assertEqual(self.call('/api/menu-settings',before)[0],200)

    def test_finance_record_pending_and_settlement(self):
        entry={'event_date':'2026-12-18','category':'Despesa','amount':1350,'status':'PENDENTE','method':'PIX','description':'Conta fictícia'}
        p={'request_id':'finance-demo-unico','entry':entry};code,first=self.call('/api/finance/entries',p);self.assertEqual(code,201)
        code,duplicate=self.call('/api/finance/entries',p);self.assertEqual(code,200);self.assertEqual(duplicate['id'],first['id'])
        self.assertEqual(self.call('/api/finance/entries',{**p,'entry':{**entry,'amount':2000}})[0],409)
        self.assertEqual(first['direction'],'saida');self.assertEqual(first['status'],'PENDENTE');self.assertIsNone(first['settled_at'])
        code,paid=self.call('/api/finance/settle',{'id':first['id']});self.assertEqual(code,200);self.assertEqual(paid['status'],'PAGO');self.assertIsNotNone(paid['settled_at'])
        self.assertEqual(self.call('/api/finance/settle',{'id':first['id']})[1]['settled_at'],paid['settled_at'])
        self.assertEqual(len([x for x in self.call('/api/finance')[1]['entries'] if x['id']==first['id']]),1)
        self.assertEqual(self.call('/api/finance/entries',{'request_id':'finance-invalid','entry':{**entry,'event_date':'2026-02-30'}})[0],400)

    def test_role_access_and_revocation(self):
        password=secrets.token_urlsafe(20)
        code,user=self.call('/api/users',{'username':'producao_teste','password':password,'role':'Produção'});self.assertEqual(code,201);self.assertNotIn('password_hash',user)
        worker=build_opener(HTTPCookieProcessor(CookieJar()))
        def as_worker(path,data=None):
            req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'} if data is not None else {})
            try:
                with worker.open(req) as r:return r.status,json.load(r)
            except HTTPError as e:return e.code,json.load(e)
        self.assertEqual(as_worker('/api/auth/login',{'username':'producao_teste','password':password})[0],200)
        self.assertEqual(as_worker('/api/finance')[0],403);self.assertEqual(as_worker('/api/users')[0],403)
        payload={'customer':'Cliente perfil','phone':'11999999999','address':'Rua sigilosa','payment':'PIX','delivery':500,'discount':0,'items':[{'size':'500 ml','qty':1,'complements':[],'extras':[]}]}
        order=self.call('/api/orders',{'request_id':'pedido-perfis','order':payload})[1]
        self.assertEqual(self.call('/api/status',{'id':order['id'],'status':'CONFIRMADOS','expected_status':'RECEBIDOS'})[0],200)
        code,view=as_worker('/api/state');self.assertEqual(code,200)
        shown=next(x for x in view['orders'] if x['id']==order['id']);self.assertNotIn('address',shown);self.assertNotIn('phone',shown);self.assertNotIn('total',shown)
        self.assertEqual(as_worker('/api/status',{'id':order['id'],'status':'CANCELADOS','expected_status':'CONFIRMADOS'})[0],403)
        code,response=as_worker('/api/status',{'id':order['id'],'status':'EM PRODUÇÃO','expected_status':'CONFIRMADOS'});self.assertEqual(code,200);self.assertEqual(set(response),{'id','status','updated_at'})
        self.assertEqual(as_worker('/api/status',{'id':order['id'],'status':'PRONTOS','expected_status':'EM PRODUÇÃO'})[0],200)
        self.assertEqual(self.call('/api/users/update',{'id':user['id'],'role':'Produção','active':False})[0],200)
        self.assertEqual(as_worker('/api/state')[0],401)
        self.assertEqual(self.call('/api/users/update',{'id':user['id'],'role':'Produção','active':True})[0],200)
        self.assertEqual(as_worker('/api/state')[0],401)
        self.assertEqual(as_worker('/api/auth/login',{'username':'producao_teste','password':password})[0],200)
    def test_attendant_and_courier_permissions(self):
        passwd=secrets.token_urlsafe(20); self.assertEqual(self.call('/api/users',{'username':'atendente_teste','password':passwd,'role':'Atendente'})[0],201)
        attendant=build_opener(HTTPCookieProcessor(CookieJar()))
        def call_as(opener,path,data=None):
            req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'} if data is not None else {})
            try:
                with opener.open(req) as r:return r.status,json.load(r)
            except HTTPError as e:return e.code,json.load(e)
        self.assertEqual(call_as(attendant,'/api/auth/login',{'username':'atendente_teste','password':passwd})[0],200)
        self.assertEqual(call_as(attendant,'/api/finance')[0],403)
        self.assertEqual(call_as(attendant,'/api/menu-settings',{'open':False,'enabled_sizes':[],'delivery':None})[0],403)
        order={'customer':'Cliente entrega','phone':'11999999999','address':'Rua exemplo','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        created=call_as(attendant,'/api/orders',{'request_id':'pedido-entrega-perfil','pricing_version':self.call('/api/state')[1]['pricing_version'],'order':order});self.assertEqual(created[0],201);oid=created[1]['id']
        for before,after in [('RECEBIDOS','CONFIRMADOS'),('CONFIRMADOS','EM PRODUÇÃO'),('EM PRODUÇÃO','PRONTOS')]:
            self.assertEqual(call_as(attendant,'/api/status',{'id':oid,'status':after,'expected_status':before})[0],200)
        courier_pass=secrets.token_urlsafe(20);self.assertEqual(self.call('/api/users',{'username':'entregador_teste','password':courier_pass,'role':'Entregador'})[0],201)
        courier=build_opener(HTTPCookieProcessor(CookieJar()));self.assertEqual(call_as(courier,'/api/auth/login',{'username':'entregador_teste','password':courier_pass})[0],200)
        shown=next(x for x in call_as(courier,'/api/state')[1]['orders'] if x['id']==oid);self.assertIn('address',shown);self.assertNotIn('total',shown);self.assertNotIn('items',shown)
        self.assertEqual(call_as(courier,'/api/status',{'id':oid,'status':'CANCELADOS','expected_status':'PRONTOS'})[0],403)
        code,answer=call_as(courier,'/api/status',{'id':oid,'status':'COM MOTOBOY','expected_status':'PRONTOS'});self.assertEqual(code,200);self.assertEqual(set(answer),{'id','status','updated_at'})
        self.assertEqual(call_as(courier,'/api/status',{'id':oid,'status':'ENTREGUES','expected_status':'COM MOTOBOY'})[0],200)
    def test_authentication_required_and_menu_is_public(self):
        with self.assertRaises(HTTPError) as cm:urlopen(self.base+'/api/state')
        self.assertEqual(cm.exception.code,401)
        with urlopen(self.base+'/api/menu') as r:self.assertEqual(r.status,200)
        self.assertEqual(self.call('/api/auth/bootstrap',{'username':'outro_adm','password':secrets.token_urlsafe(20)})[0],403)
        user=self.call('/api/auth/status')[1]['user']
        self.assertEqual(self.call('/api/users/update',{'id':user['id'],'role':'Atendente','active':False})[0],400)

    def test_browser_security_headers_and_json_content_type(self):
        with urlopen(self.base+'/') as response:
            self.assertEqual(response.headers.get('X-Frame-Options'),'DENY')
            self.assertEqual(response.headers.get('X-Content-Type-Options'),'nosniff')
            self.assertIn("frame-ancestors 'none'",response.headers.get('Content-Security-Policy',''))
        req=Request(self.base+'/api/auth/login',data=b'{}',headers={'Content-Type':'text/plain'})
        with self.assertRaises(HTTPError) as cm:urlopen(req)
        self.assertEqual(cm.exception.code,415)

    def test_manual_price_change_requires_refresh(self):
        old=self.call('/api/state')[1];settings=old['settings'];version=old['pricing_version']
        raw={'customer':'Teste preço','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        payload={'request_id':'teste-preco-antigo','pricing_version':version,'order':raw}
        existing={**payload,'request_id':'teste-preco-ja-confirmado','order':{**raw,'customer':'Pedido confirmado'}}
        created=self.call('/api/orders',existing);self.assertEqual(created[0],201)
        changed={**settings,'prices':{**settings['prices'],'300 ml':settings['prices']['300 ml']+100}}
        try:
            self.assertEqual(self.call('/api/settings',changed)[0],200)
            retried=self.call('/api/orders',existing);self.assertEqual(retried[0],200);self.assertEqual(retried[1]['id'],created[1]['id'])
            code,error=self.call('/api/orders',payload);self.assertEqual(code,409);self.assertEqual(error['code'],'PRICE_CHANGED')
            self.assertFalse(any(x['customer']=='Teste preço' for x in self.call('/api/state')[1]['orders']))
        finally:self.call('/api/settings',settings)

    def test_cash_simultaneous_open_across_connections(self):
        import cash
        barrier=threading.Barrier(2);results=[];operator=self.call('/api/state')[1]['user']
        def attempt(i):
            try:
                with server.connect() as c:
                    barrier.wait(timeout=5);c.execute('BEGIN IMMEDIATE')
                    cash.open_shift(c,operator,{'request_id':'race-open-'+str(i),'opening_amount':0},server.now(),server.audit);c.commit();results.append('created')
            except cash.Conflict:results.append('conflict')
        threads=[threading.Thread(target=attempt,args=(i,)) for i in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(10)
        self.assertEqual(sorted(results),['conflict','created'])
        sid=self.call('/api/cash')[1]['current']['shift']['id']
        self.assertEqual(self.call('/api/cash/close',{'request_id':'race-close','shift_id':sid,'counted_cash':0,'reason':''})[0],201)

    def test_cash_shift_movements_reversal_and_audit(self):
        opened={'request_id':'cash-open-1','opening_amount':10000}
        code,out=self.call('/api/cash/open',opened);self.assertEqual(code,201);sid=out['shift']['id']
        self.assertEqual(self.call('/api/cash/open',{**opened,'initiator_id':999999})[0],403)
        self.assertEqual(self.call('/api/cash/open',opened)[0],200)
        self.assertEqual(self.call('/api/cash/open',{'request_id':'cash-open-2','opening_amount':0})[0],409)
        receipt={'request_id':'cash-receipt-1','shift_id':sid,'kind':'RECEBIMENTO','method':'PIX','amount':2000,'order_id':None,'description':'Recebimento confirmado'}
        self.assertEqual(self.call('/api/cash/movement',receipt)[0],201);self.assertEqual(self.call('/api/cash/movement',receipt)[0],200)
        change={**receipt,'amount':3000};self.assertEqual(self.call('/api/cash/movement',change)[0],409)
        cash_in={**receipt,'request_id':'cash-money-1','method':'Dinheiro','amount':3000}
        created=self.call('/api/cash/movement',cash_in);self.assertEqual(created[0],201);mid=created[1]['id']
        self.assertEqual(self.call('/api/cash/movement',{**cash_in,'request_id':'cash-too-much','kind':'SANGRIA','amount':20000})[0],400)
        snapshot=self.call('/api/cash')[1]['current'];self.assertEqual(snapshot['expected_cash'],13000);self.assertEqual(snapshot['receipts']['PIX'],2000)
        self.assertEqual(self.call('/api/cash/close',{'request_id':'cash-close-bad','shift_id':sid,'counted_cash':12000,'reason':''})[0],400)
        close={'request_id':'cash-close-1','shift_id':sid,'counted_cash':12000,'reason':'Diferença conferida'}
        code,result=self.call('/api/cash/close',close);self.assertEqual(code,201);self.assertEqual(result['shift']['difference'],-1000)
        self.assertEqual(self.call('/api/cash/close',close)[0],200)
        detail=self.call('/api/cash/shift?id='+str(sid));self.assertEqual(detail[0],200);self.assertEqual(detail[1]['shift']['status'],'FECHADO');self.assertEqual(len(detail[1]['movements']),2)
        self.assertEqual(self.call('/api/cash/movement',{**cash_in,'request_id':'cash-closed-move'})[0],409)
        second=self.call('/api/cash/open',{'request_id':'cash-open-next','opening_amount':12000})[1]['shift']['id']
        reverse={'request_id':'cash-reverse-1','shift_id':second,'original_id':mid,'reason':'Correção registrada'}
        self.assertEqual(self.call('/api/cash/reverse',reverse)[0],201);self.assertEqual(self.call('/api/cash/reverse',reverse)[0],200)
        self.assertEqual(self.call('/api/cash/reverse',{**reverse,'request_id':'cash-reverse-again'})[0],409)
        self.assertEqual(self.call('/api/cash')[1]['current']['expected_cash'],9000)
        self.assertEqual(self.call('/api/cash/close',{'request_id':'cash-close-2','shift_id':second,'counted_cash':9000,'reason':''})[0],201)
        events=self.call('/api/audit')[1]['events'];actions=[e['action'] for e in events]
        for action in ('CAIXA_ABERTO','CAIXA_MOVIMENTO','CAIXA_ESTORNO','CAIXA_FECHADO'):self.assertIn(action,actions)
        self.assertFalse(any('password_hash' in e['details'] for e in events))

    def test_cash_order_uniqueness_and_role_separation(self):
        self.assertEqual(self.call('/api/cash/open',{'request_id':'cash-test-link','opening_amount':0})[0],201)
        sid=self.call('/api/cash')[1]['current']['shift']['id']
        raw={'customer':'Caixa fictício','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        order=self.call('/api/orders',{'request_id':'cash-linked-order','order':raw})[1]
        movement={'request_id':'cash-linked-move','shift_id':sid,'kind':'RECEBIMENTO','method':'PIX','amount':order['total'],'order_id':order['id'],'description':'Pagamento informado'}
        self.assertEqual(self.call('/api/cash/movement',{**movement,'amount':1})[0],400)
        self.assertEqual(self.call('/api/cash/movement',movement)[0],201)
        self.assertEqual(self.call('/api/cash/movement',{**movement,'request_id':'cash-linked-duplicate'})[0],409)
        password=secrets.token_urlsafe(20);self.assertEqual(self.call('/api/users',{'username':'audit_prod','password':password,'role':'Produção'})[0],201)
        guest=build_opener(HTTPCookieProcessor(CookieJar()))
        def guest_call(path,data=None):
            req=Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers={'Content-Type':'application/json'} if data is not None else {})
            try:
                with guest.open(req) as r:return r.status
            except HTTPError as e:return e.code
        self.assertEqual(guest_call('/api/auth/login',{'username':'audit_prod','password':password}),200)
        self.assertEqual(guest_call('/api/audit'),403);self.assertEqual(guest_call('/api/cash'),403);self.assertEqual(guest_call('/api/fiscal'),403)
        self.assertIn('ACESSO_NEGADO',[e['action'] for e in self.call('/api/audit')[1]['events']])
        self.assertEqual(self.call('/api/cash/close',{'request_id':'cash-link-close','shift_id':sid,'counted_cash':0,'reason':''})[0],201)

    def test_editable_catalog_and_three_daily_promotions(self):
        with server.LOCK,server.connect() as c:old=c.execute('SELECT data FROM catalog_settings WHERE id=1').fetchone()['data']
        today=server.now()[:10];tomorrow=(server.datetime.now(server.BRT).date()+server.timedelta(days=1)).isoformat()
        slots=[{'enabled':True,'name':'Especial do dia','description':'Produto em oferta','date':today,'product':'Sorvete 400 ml','price':800},{'enabled':True,'name':'Oferta amanhã','description':'','date':tomorrow,'product':'Sorvete 400 ml','price':700},{'enabled':False,'name':'','description':'','date':'','product':'','price':None}]
        catalog={'products':[{'name':'Sorvete 400 ml','price':1200,'limit':1,'enabled':True},{'name':'Produto oculto','price':1000,'limit':0,'enabled':False}],'complements':['Banana'],'extras':[{'name':'Calda especial','price':250}],'promotions':slots}
        before=self.call('/api/menu')[1]['version']
        try:
            self.assertEqual(self.call('/api/catalog',catalog)[0],200)
            menu=self.call('/api/menu')[1];self.assertNotEqual(menu['version'],before);self.assertEqual(len(menu['promotions']),1);self.assertEqual(menu['promotions'][0]['name'],'Especial do dia');self.assertEqual([x['name'] for x in menu['sizes']],['Sorvete 400 ml'])
            raw={'customer':'Cliente promo','phone':'11999999999','address':'Rua teste','payment':'PIX','notes':'','items':[{'size':'Sorvete 400 ml','promotion_id':0,'qty':2,'complements':['Banana'],'extras':['Calda especial'],'notes':''}]}
            payload={'request_id':'promo-day-test','catalog_version':menu['version'],'order':raw}
            self.assertEqual(self.call('/api/menu/orders',{**payload,'catalog_version':before})[0],409)
            wrong={**raw,'items':[{**raw['items'][0],'promotion_id':1}]}
            self.assertEqual(self.call('/api/menu/orders',{**payload,'request_id':'promo-wrong-day','order':wrong})[0],400)
            code,order=self.call('/api/menu/orders',payload);self.assertEqual(code,201);self.assertEqual(order['total'],2600)
            saved=next(x for x in self.call('/api/state')[1]['orders'] if x['id']==order['id']);self.assertEqual(saved['items'][0]['promotion'],'Especial do dia');self.assertEqual(saved['items'][0]['base_price'],800)
            self.assertEqual(self.call('/api/menu/orders',payload)[1]['id'],order['id'])
            invalid={**catalog,'promotions':slots[:2]};self.assertEqual(self.call('/api/catalog',invalid)[0],400)
        finally:
            with server.LOCK,server.connect() as c:c.execute('UPDATE catalog_settings SET data=? WHERE id=1',(old,));c.commit()

    def test_audit_failed_login_without_password(self):
        guest=build_opener(HTTPCookieProcessor(CookieJar()));password='Senha-ficticia-teste-123'
        req=Request(self.base+'/api/auth/login',data=json.dumps({'username':'naoexiste_teste','password':password}).encode(),headers={'Content-Type':'application/json'})
        with self.assertRaises(HTTPError) as error:guest.open(req)
        self.assertEqual(error.exception.code,401)
        events=self.call('/api/audit')[1]['events'];event=next(e for e in events if e['action']=='LOGIN_NEGADO' and e['actor']=='naoexiste_teste')
        self.assertNotIn(password,json.dumps(event));self.assertNotIn('zupi_session',json.dumps(event))

    def test_fixed_promotion_recipe_pause_and_deletion(self):
        with server.LOCK,server.connect() as c:old=c.execute('SELECT data FROM catalog_settings WHERE id=1').fetchone()['data']
        today=server.now()[:10]
        fixed={'enabled':True,'name':'Açaí especial','description':'Montagem definida','date':today,'product':'Açaí 500 ml','price':1200,'recipe_fixed':True,'complements':['Leite condensado','Leite em pó'],'extras':['Nutella']}
        blank={'enabled':False,'name':'','description':'','date':'','product':'','price':None,'recipe_fixed':True,'complements':[],'extras':[]}
        catalog={'products':[{'name':'Açaí 500 ml','price':1600,'limit':1,'enabled':True}],'complements':['Leite condensado','Leite em pó'],'extras':[{'name':'Nutella','price':300}],'promotions':[fixed,blank,blank]}
        try:
            self.assertEqual(self.call('/api/catalog',catalog)[0],200)
            view=self.call('/api/menu')[1];promo=view['promotions'][0]
            self.assertTrue(promo['recipe_fixed']);self.assertEqual(promo['complements'],['Leite condensado','Leite em pó']);self.assertEqual(promo['extras'],['Nutella'])
            item={'size':'Açaí 500 ml','promotion_id':0,'qty':2,'complements':['Leite em pó','Leite condensado'],'extras':['Nutella'],'notes':''}
            raw={'customer':'Promo fixa fictícia','phone':'11999999999','address':'Rua teste','payment':'PIX','notes':'','items':[item]}
            payload={'request_id':'promo-fixed-valid','catalog_version':view['version'],'order':raw}
            for new_item in [{**item,'complements':['Leite em pó']},{**item,'extras':[]},{**item,'notes':'sem leite'}]:
                invalid={**payload,'request_id':'invalid-'+str(len(new_item['complements']))+str(len(new_item['extras']))+new_item['notes'],'order':{**raw,'items':[new_item]}}
                self.assertEqual(self.call('/api/menu/orders',invalid)[0],400)
            code,order=self.call('/api/menu/orders',payload);self.assertEqual(code,201);self.assertEqual(order['total'],2900)
            saved=next(x for x in self.call('/api/state')[1]['orders'] if x['id']==order['id'])['items'][0]
            self.assertEqual(saved['unit_price'],1200);self.assertEqual(saved['extras'][0]['price'],0);self.assertEqual(saved['complements'],fixed['complements'])
            paused={**catalog,'promotions':[{**fixed,'enabled':False},blank,blank]}
            self.assertEqual(self.call('/api/catalog',paused)[0],200);self.assertEqual(self.call('/api/menu')[1]['promotions'],[])
            self.assertEqual(self.call('/api/menu/orders',{**payload,'request_id':'promo-fixed-paused'})[0],409)
            self.assertEqual(self.call('/api/catalog',catalog)[0],200);self.assertEqual(len(self.call('/api/menu')[1]['promotions']),1)
            self.assertEqual(self.call('/api/catalog',{**catalog,'promotions':[blank,blank,blank]})[0],200)
            self.assertEqual(self.call('/api/menu')[1]['promotions'],[])
            saved_after=next(x for x in self.call('/api/state')[1]['orders'] if x['id']==order['id'])['items'][0]
            self.assertEqual(saved_after,saved)
            self.assertEqual(self.call('/api/menu/orders',payload)[1]['id'],order['id'])
        finally:
            with server.LOCK,server.connect() as c:c.execute('UPDATE catalog_settings SET data=? WHERE id=1',(old,));c.commit()

    def test_fiscal_remains_not_issued_and_real_dispatch_blocked(self):
        raw={'customer':'Fiscal teste','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        oid=self.call('/api/orders',{'request_id':'fiscal-queue-test','order':raw})[1]['id']
        for a,b in [('RECEBIDOS','CONFIRMADOS'),('CONFIRMADOS','EM PRODUÇÃO'),('EM PRODUÇÃO','PRONTOS')]:
            self.assertEqual(self.call('/api/status',{'id':oid,'status':b,'expected_status':a})[0],200)
        try:
            server.DEMO=False
            self.assertEqual(self.call('/api/status',{'id':oid,'status':'COM MOTOBOY','expected_status':'PRONTOS'})[0],409)
        finally:server.DEMO=True
        self.assertEqual(self.call('/api/status',{'id':oid,'status':'COM MOTOBOY','expected_status':'PRONTOS'})[0],200)
        fiscal=self.call('/api/fiscal')[1];self.assertFalse(fiscal['emission_active'])
        item=next(x for x in fiscal['items'] if x['order_id']==oid);self.assertEqual(item['status'],'NAO_EMITIDO_CONFIGURACAO_PENDENTE')

    def test_configuration_read_with_mapping_rows(self):
        class FakeCursor:
            def fetchone(self):return {'data':'{"ok":true}'}
        class FakeConnection:
            def execute(self,sql):return FakeCursor()
        c=FakeConnection()
        self.assertTrue(server.get_settings(c)['ok']);self.assertTrue(server.get_menu_settings(c)['ok']);self.assertTrue(server.get_integration_settings(c)['ok'])

    def test_stale_status_and_skipping_are_rejected(self):
        raw={'customer':'Teste status','phone':'11999999999','address':'Rua teste','payment':'PIX','delivery':0,'discount':0,'items':[{'size':'300 ml','qty':1,'complements':[],'extras':[]}]}
        oid=self.call('/api/orders',{'request_id':'teste-status-concorrente','order':raw})[1]['id']
        self.assertEqual(self.call('/api/status',{'id':oid,'status':'PRONTOS','expected_status':'RECEBIDOS'})[0],400)
        self.assertEqual(self.call('/api/status',{'id':oid,'status':'CONFIRMADOS','expected_status':'RECEBIDOS'})[0],200)
        self.assertEqual(self.call('/api/status',{'id':oid,'status':'EM PRODUÇÃO','expected_status':'RECEBIDOS'})[0],409)
        self.assertEqual(self.call('/api/status',{'id':oid,'status':'RECEBIDOS','expected_status':'CONFIRMADOS'})[0],400)
        current=next(x for x in self.call('/api/state')[1]['orders'] if x['id']==oid)
        self.assertEqual(current['status'],'CONFIRMADOS');self.assertEqual(len(current['history']),2)

    def test_bad_origin(self):
        req=Request(self.base+'/api/status',data=b'{}',headers={'Content-Type':'application/json','Origin':'https://example.com'})
        with self.assertRaises(HTTPError) as cm: urlopen(req)
        self.assertEqual(cm.exception.code,403)
    def test_restart_database_persistence(self):
        before=self.call('/api/state')[1]['orders']
        server.setup()
        after=self.call('/api/state')[1]['orders']
        self.assertEqual(before,after)

if __name__=='__main__': unittest.main(verbosity=2)
