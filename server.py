#!/usr/bin/env python3
"""ZUPI - fase 1. Servidor local com biblioteca padrão e SQLite."""
import argparse
import hashlib
import getpass
import json
import os
import re
import sqlite3
import sys
import threading
import uuid
import warnings
import guided
import auth
import cash
import whatsapp_connector
from http.cookies import SimpleCookie
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    from psycopg import Error as PostgreSQLError
except ImportError:
    class PostgreSQLError(Exception):
        """Marcador para testes quando o adaptador PostgreSQL não está instalado."""

ROOT = Path(__file__).resolve().parent
BRT = timezone(timedelta(hours=-3))
STATUSES = ['RECEBIDOS', 'CONFIRMADOS', 'EM PRODUÇÃO', 'PRONTOS', 'COM MOTOBOY', 'ENTREGUES', 'CANCELADOS']
COMPLEMENTS = ['Banana', 'Morango', 'Granola', 'Leite em pó', 'Paçoca', 'Leite condensado', 'Confetes', 'Ovomaltine']
SIZES = ['300 ml', '400 ml', '500 ml', '700 ml']
EXTRAS = ['Nutella', 'Morango extra', 'Leite em pó extra', 'Cobertura extra']
FINANCE_CATEGORIES = {'Recebimento':'entrada', 'Aporte':'entrada', 'Despesa':'saida', 'Compra de estoque':'saida', 'Pagamento a motoboy':'saida', 'Retirada pessoal':'saida'}
LOCK = threading.RLock()
# A hospedagem precisa ser explicitamente configurada; importações/testes permanecem locais.
HOSTED = False
PUBLIC_ORIGIN = ''
PUBLIC_HOST = ''
WA = whatsapp_connector.config({})

def validate_public_origin(value):
    """Uma única origem HTTPS canônica, sem caminhos, curingas ou credenciais."""
    if not isinstance(value, str) or not re.fullmatch(r'https://[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?', value):
        raise ValueError('ZUPI_PUBLIC_ORIGIN deve ser uma origem HTTPS canônica, sem caminho.')
    parsed = urlparse(value)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError('Porta pública inválida.')
    host = parsed.hostname
    if not host or '..' in host or any(not label or label.startswith('-') or label.endswith('-') or len(label)>63 for label in host.split('.')) or (port is not None and not 1 <= port <= 65535):
        raise ValueError('Host ou porta pública inválida.')
    if port == 443:
        raise ValueError('Omita a porta padrão 443 na origem pública.')
    return value, parsed.netloc

def initialize_admin(name, password):
    """Operação privada de terminal; nunca cria sessão nem aceita bootstrap remoto."""
    name = auth.username(name)
    hashed = auth.password_hash(password)
    with LOCK, connect() as c:
        lock_bootstrap(c)
        if c.execute('SELECT 1 FROM users LIMIT 1').fetchone():
            raise ValueError('A configuração inicial já foi concluída.')
        row = c.execute('INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?) RETURNING id',(name,hashed,'Administrador',1,now())).fetchone()
        audit(c,{'id':row['id'],'username':name,'role':'Administrador'},'ADMIN_INICIAL_CRIADO','usuario',row['id'])
        c.commit()
    return name

def now():
    return datetime.now(BRT).isoformat(timespec='seconds')

def money(v, label, optional=False):
    if optional and v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 100000000:
        raise ValueError(label + ' deve ser um valor válido em centavos.')
    return v

def text(v, label, required=False, maxlen=300):
    if not isinstance(v, str) or len(v) > maxlen or (required and not v.strip()):
        raise ValueError(label + ' inválido ou ausente.')
    return v.strip()

class PgConnection:
    def __init__(self, url):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:
            raise RuntimeError('Para PostgreSQL, instale psycopg[binary].') from e
        extra = {}
        if 'sslrootcert=' not in url or 'sslrootcert=system' in url:
            # O OpenSSL embutido no psycopg pode não achar os certificados do sistema; usa o pacote certifi.
            try:
                import certifi
                extra['sslrootcert'] = certifi.where()
            except ImportError:
                pass
        self.conn = psycopg.connect(url, row_factory=dict_row, **extra)
    def __enter__(self): return self
    def __exit__(self, typ, value, tb):
        try:
            if typ: self.conn.rollback()
            else: self.conn.commit()
        finally: self.conn.close()
    def execute(self, sql, args=()): return self.conn.execute(sql.replace('?', '%s'), args)
    def executescript(self, sql):
        # Remove comentários de linha antes de dividir: um ';' em comentário quebraria o comando.
        sql='\n'.join(line for line in sql.splitlines() if not line.strip().startswith('--'))
        for stmt in sql.split(';'):
            if stmt.strip(): self.execute(stmt)
    def commit(self): self.conn.commit()

class LocalConnection(sqlite3.Connection):
    def __exit__(self, typ, value, tb):
        try: return super().__exit__(typ, value, tb)
        finally: self.close()

def connect():
    if DATABASE_URL: return PgConnection(DATABASE_URL)
    c = sqlite3.connect(DB, timeout=15, factory=LocalConnection)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c

def lock_bootstrap(c):
    # Serializa a verificação e criação inicial entre processos que usam este banco.
    if DATABASE_URL:
        c.execute('SELECT pg_advisory_xact_lock(?)',(5904072361901,))
    else:
        c.execute('BEGIN IMMEDIATE')

def lock_cash(c):
    # Uma operação de caixa por vez, também entre processos e aparelhos; libera no fim da transação.
    if DATABASE_URL:
        c.execute('SELECT pg_advisory_xact_lock(?)',(5904072361902,))
    else:
        c.execute('BEGIN IMMEDIATE')

def setup():
    with connect() as c:
        schema = '''
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS auth_sessions (token_hash TEXT PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id), expires_at DOUBLE PRECISION NOT NULL);
        CREATE INDEX IF NOT EXISTS auth_sessions_user ON auth_sessions(user_id);
        CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at);
        CREATE TABLE IF NOT EXISTS auth_login_limits (scope TEXT PRIMARY KEY, window_start DOUBLE PRECISION NOT NULL, attempts INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS integration_settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS menu_settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS catalog_settings (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT);
        CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS finance_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, created_at TEXT NOT NULL, event_date TEXT NOT NULL, category TEXT NOT NULL, amount INTEGER NOT NULL, description TEXT NOT NULL, method TEXT NOT NULL, status TEXT NOT NULL, settled_at TEXT);
        CREATE TABLE IF NOT EXISTS finance_history (id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL REFERENCES finance_entries(id), at TEXT NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor_id INTEGER, actor TEXT NOT NULL, role TEXT NOT NULL, action TEXT NOT NULL, target_type TEXT NOT NULL, target_id INTEGER, details TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cash_shifts (id INTEGER PRIMARY KEY AUTOINCREMENT, open_request TEXT UNIQUE NOT NULL, open_hash TEXT NOT NULL, opened_at TEXT NOT NULL, opened_by INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL, opening_amount INTEGER NOT NULL, closed_at TEXT, closed_by INTEGER REFERENCES users(id), expected_cash INTEGER, counted_cash INTEGER, difference INTEGER, close_reason TEXT, close_request TEXT UNIQUE, close_hash TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_cash ON cash_shifts(status) WHERE status='ABERTO';
        CREATE TABLE IF NOT EXISTS cash_movements (id INTEGER PRIMARY KEY AUTOINCREMENT, shift_id INTEGER NOT NULL REFERENCES cash_shifts(id), request_id TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, created_at TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id), kind TEXT NOT NULL, method TEXT NOT NULL, amount INTEGER NOT NULL, description TEXT NOT NULL, order_id INTEGER REFERENCES orders(id));
        CREATE UNIQUE INDEX IF NOT EXISTS one_cash_receipt_per_order ON cash_movements(order_id) WHERE order_id IS NOT NULL;
        CREATE TABLE IF NOT EXISTS cash_reversals (id INTEGER PRIMARY KEY AUTOINCREMENT, shift_id INTEGER NOT NULL REFERENCES cash_shifts(id), original_id INTEGER NOT NULL UNIQUE REFERENCES cash_movements(id), request_id TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, created_at TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES users(id), reason TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fiscal_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id), created_at TEXT NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id), at TEXT NOT NULL, previous TEXT, status TEXT NOT NULL);
        -- Estrutura reservada para integração futura, sem importadores ou webhooks ativos.
        CREATE TABLE IF NOT EXISTS integration_order_refs (id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, merchant_ref TEXT NOT NULL, external_order_id TEXT NOT NULL, order_id INTEGER NOT NULL REFERENCES orders(id), created_at TEXT NOT NULL, UNIQUE(provider, merchant_ref, external_order_id));
        CREATE TABLE IF NOT EXISTS integration_event_refs (id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, merchant_ref TEXT NOT NULL, external_event_id TEXT NOT NULL, received_at TEXT NOT NULL, processed_at TEXT, UNIQUE(provider, merchant_ref, external_event_id));
        CREATE TABLE IF NOT EXISTS demo_guided_sessions (id TEXT PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS demo_guided_events (session_id TEXT NOT NULL REFERENCES demo_guided_sessions(id), event_id TEXT NOT NULL, answer_hash TEXT NOT NULL, response TEXT NOT NULL, PRIMARY KEY(session_id,event_id));
        '''
        schema += whatsapp_connector.SCHEMA
        schema += 'CREATE TABLE IF NOT EXISTS auth_must_change (user_id BIGINT PRIMARY KEY REFERENCES users(id));'
        if DATABASE_URL: schema = schema.replace('INTEGER PRIMARY KEY AUTOINCREMENT', 'BIGSERIAL PRIMARY KEY')
        c.executescript(schema)
        if not c.execute('SELECT 1 FROM settings').fetchone():
            example = DEMO
            settings = {'business':'ZUPI Açaí e Sorvetes', 'prices':{s: ([1200,1500,1800,2300][i] if example else None) for i,s in enumerate(SIZES)}, 'extra_prices':{s:(300 if example else None) for s in EXTRAS}, 'free_limits':{s: 3 for s in SIZES}, 'delay_minutes':30}
            c.execute('INSERT INTO settings VALUES(1,?) ON CONFLICT(id) DO NOTHING', (json.dumps(settings, ensure_ascii=False),))
        c.execute('INSERT INTO integration_settings VALUES(1,?) ON CONFLICT(id) DO NOTHING', (json.dumps({'ifood_store_id':'','aiqfome_store_id':'','whatsapp_phone':''}),))
        menu={'open':bool(DEMO),'enabled_sizes':SIZES[:], 'delivery':500 if DEMO else None}
        c.execute('INSERT INTO menu_settings VALUES(1,?) ON CONFLICT(id) DO NOTHING',(json.dumps(menu,ensure_ascii=False),))
        c.execute('INSERT INTO catalog_settings(id,data) VALUES(1,NULL) ON CONFLICT(id) DO NOTHING')

def get_menu_settings(c):
    return json.loads(c.execute('SELECT data FROM menu_settings WHERE id=1').fetchone()['data'])

def catalog_settings(c):
    row=c.execute('SELECT data FROM catalog_settings WHERE id=1').fetchone()
    if row and row['data'] is not None:return json.loads(row['data']),True
    s=get_settings(c);m=get_menu_settings(c)
    return {'products':[{'name':x,'price':s['prices'][x],'limit':s['free_limits'][x],'enabled':x in m['enabled_sizes']} for x in SIZES],'complements':COMPLEMENTS[:],'extras':[{'name':x,'price':s['extra_prices'][x]} for x in EXTRAS if s['extra_prices'][x] is not None],'promotions':[{'enabled':False,'name':'','description':'','date':'','product':'','price':None} for _ in range(3)]},False

def public_menu(c):
    s=get_settings(c);m=get_menu_settings(c);catalog,custom=catalog_settings(c)
    sizes=[{'name':x['name'],'price':x['price'],'limit':x['limit']} for x in catalog['products'] if x['enabled'] and x['price'] is not None]
    today=datetime.now(BRT).date().isoformat()
    promos=[{'id':i,'name':p['name'],'description':p['description'],'product':p['product'],'price':p['price'],'recipe_fixed':p.get('recipe_fixed',False),'complements':p.get('complements',[]),'extras':p.get('extras',[])} for i,p in enumerate(catalog['promotions']) if p['enabled'] and p['date']==today and p['product'] in [x['name'] for x in sizes]]
    view={'demo':DEMO,'preview':HOSTED,'business':s['business'],'open':m['open'],'delivery':m['delivery'],'sizes':sizes,'complements':catalog['complements'],'extras':catalog['extras'],'promotions':promos,'custom_catalog':custom}
    view['version']=hashlib.sha256(json.dumps(view,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return view

def validate_menu_settings(d):
    if not isinstance(d,dict) or not isinstance(d.get('open'),bool): raise ValueError('Configuração do cardápio inválida.')
    sizes=d.get('enabled_sizes')
    if not isinstance(sizes,list) or any(s not in SIZES for s in sizes) or len(set(sizes))!=len(sizes): raise ValueError('Tamanhos inválidos.')
    fee=money(d.get('delivery'), 'Taxa de entrega',True)
    if d['open'] and fee is None: raise ValueError('Configure a taxa de entrega antes de abrir.')
    return {'open':d['open'],'enabled_sizes':sizes,'delivery':fee}

def validate_catalog(d):
    if not isinstance(d,dict):raise ValueError('Cardápio inválido.')
    products=d.get('products');complements=d.get('complements');extras=d.get('extras');promos=d.get('promotions')
    if not isinstance(products,list) or not 1<=len(products)<=30:raise ValueError('Cadastre entre 1 e 30 produtos.')
    if not isinstance(complements,list) or len(complements)>30:raise ValueError('Cadastre até 30 complementos.')
    comps=[text(x,'Complemento',True,100) for x in complements]
    if len({x.casefold() for x in comps})!=len(comps):raise ValueError('Há complementos repetidos.')
    out=[]
    for p in products:
        if not isinstance(p,dict) or not isinstance(p.get('enabled'),bool):raise ValueError('Produto inválido.')
        name=text(p.get('name'),'Nome do produto',True,100);price=money(p.get('price'),'Preço de '+name,True);limit=p.get('limit')
        if isinstance(limit,bool) or not isinstance(limit,int) or not 0<=limit<=len(comps):raise ValueError('Limite de complementos inválido em '+name+'.')
        if p['enabled'] and price is None:raise ValueError('Informe o preço do produto ativo '+name+'.')
        out.append({'name':name,'price':price,'limit':limit,'enabled':p['enabled']})
    if len({x['name'].casefold() for x in out})!=len(out):raise ValueError('Há produtos com nomes repetidos.')
    if not isinstance(extras,list) or len(extras)>30:raise ValueError('Cadastre até 30 adicionais.')
    ext=[]
    for x in extras:
        if not isinstance(x,dict):raise ValueError('Adicional inválido.')
        ext.append({'name':text(x.get('name'),'Nome do adicional',True,100),'price':money(x.get('price'),'Preço do adicional')})
    if len({x['name'].casefold() for x in ext})!=len(ext):raise ValueError('Há adicionais repetidos.')
    if not isinstance(promos,list) or len(promos)!=3:raise ValueError('Configure exatamente três espaços de promoção.')
    promotions=[]
    for p in promos:
        if not isinstance(p,dict) or not isinstance(p.get('enabled'),bool):raise ValueError('Promoção inválida.')
        fixed=p.get('recipe_fixed',False)
        if not isinstance(fixed,bool):raise ValueError('Configuração de montagem inválida.')
        included_complements=p.get('complements',[]);included_extras=p.get('extras',[])
        for values,allowed,label in [(included_complements,comps,'Complementos'),(included_extras,[e['name'] for e in ext],'Adicionais')]:
            if not isinstance(values,list) or any(not isinstance(x,str) or x not in allowed for x in values) or len(values)!=len(set(values)):raise ValueError(label+' da promoção inválidos, repetidos ou removidos do cardápio.')
        if not fixed and (included_complements or included_extras):raise ValueError('A montagem precisa estar definida como fixa.')
        item={'enabled':p['enabled'],'name':text(p.get('name',''),'Nome da promoção',False,100),'description':text(p.get('description',''),'Descrição da promoção',False,250),'date':text(p.get('date',''),'Data da promoção',False,10),'product':text(p.get('product',''),'Produto da promoção',False,100),'price':money(p.get('price'),'Preço promocional',True),'recipe_fixed':fixed,'complements':included_complements[:],'extras':included_extras[:]}
        if item['date']:
            try:
                if date.fromisoformat(item['date']).isoformat()!=item['date']:raise ValueError()
            except ValueError:raise ValueError('Data da promoção inválida.')
        if item['enabled'] and (not item['name'] or not item['date'] or item['price'] is None or item['product'] not in [x['name'] for x in out if x['enabled']]):raise ValueError('Para ativar a promoção informe nome, data, preço e produto ativo.')
        promotions.append(item)
    return {'products':out,'complements':comps,'extras':ext,'promotions':promotions}

def get_integration_settings(c):
    return json.loads(c.execute('SELECT data FROM integration_settings WHERE id=1').fetchone()['data'])

def validate_integration_settings(d):
    if not isinstance(d,dict): raise ValueError('Dados de integração inválidos.')
    ifood=text(d.get('ifood_store_id',''), 'Identificador da loja iFood',False,36)
    if ifood:
        try:
            ifood=str(uuid.UUID(ifood))
        except (ValueError,AttributeError): raise ValueError('ID iFood inválido. Use o UUID da loja, não uma credencial.')
    aiq=text(d.get('aiqfome_store_id',''), 'Identificador da loja aiqfome',False,30)
    if aiq and not re.fullmatch(r'[0-9]{1,30}',aiq): raise ValueError('ID aiqfome deve conter somente números.')
    phone=text(d.get('whatsapp_phone',''), 'Número WhatsApp',False,25)
    if phone:
        if not re.fullmatch(r'[0-9+() .-]+',phone): raise ValueError('Número WhatsApp inválido.')
        phone=re.sub(r'\D','',phone)
        local=phone[2:] if phone.startswith('55') and len(phone) in (12,13) else phone
        if not re.fullmatch(r'[1-9][0-9][2-9][0-9]{7,8}',local): raise ValueError('Informe um telefone brasileiro com DDD válido.')
        phone='55'+local
    return {'ifood_store_id':ifood,'aiqfome_store_id':aiq,'whatsapp_phone':phone}

def get_settings(c):
    return json.loads(c.execute('SELECT data FROM settings WHERE id=1').fetchone()['data'])

def pricing_version(c):
    settings=get_settings(c)
    values={key:settings[key] for key in ('prices','extra_prices','free_limits')}
    return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def order_out(c, r):
    o = json.loads(r['data'])
    o.update({'id':r['id'], 'status':r['status'], 'created_at':r['created_at'], 'updated_at':r['updated_at']})
    o['history'] = [dict(x) for x in c.execute('SELECT at,previous,status FROM history WHERE order_id=? ORDER BY id', (r['id'],))]
    return o

def validate_settings(d):
    if not isinstance(d, dict): raise ValueError('Configurações inválidas.')
    out = {'business':text(d.get('business'), 'Nome da empresa', True, 100), 'prices':{}, 'extra_prices':{}, 'free_limits':{}}
    for s in SIZES:
        out['prices'][s] = money(d.get('prices',{}).get(s), 'Preço '+s, True)
        n = d.get('free_limits',{}).get(s)
        if isinstance(n,bool) or not isinstance(n,int) or not 0 <= n <= len(COMPLEMENTS): raise ValueError('Limite gratuito inválido para '+s)
        out['free_limits'][s] = n
    for s in EXTRAS: out['extra_prices'][s] = money(d.get('extra_prices',{}).get(s), 'Preço de '+s, True)
    n=d.get('delay_minutes')
    if isinstance(n,bool) or not isinstance(n,int) or not 1<=n<=1440: raise ValueError('Alerta de atraso inválido.')
    out['delay_minutes']=n
    return out

def validate_finance(d):
    if not isinstance(d,dict): raise ValueError('Lançamento inválido.')
    category=text(d.get('category'), 'Categoria',True,40)
    if category not in FINANCE_CATEGORIES: raise ValueError('Categoria inválida.')
    amount=money(d.get('amount'), 'Valor')
    if amount==0: raise ValueError('O valor deve ser maior que zero.')
    event_date=text(d.get('event_date'), 'Data',True,10)
    try:
        if date.fromisoformat(event_date).isoformat()!=event_date: raise ValueError()
    except ValueError: raise ValueError('Data inválida.')
    status=d.get('status')
    if status not in ('PENDENTE','PAGO'): raise ValueError('Situação inválida.')
    method=d.get('method')
    if method not in ('PIX','Dinheiro','Cartão de débito','Cartão de crédito','Outro'): raise ValueError('Forma de pagamento inválida.')
    return {'category':category,'amount':amount,'event_date':event_date,'status':status,'method':method,'description':text(d.get('description',''),'Descrição',True,200)}

def finance_out(r):
    x=dict(r);x.pop('request_id',None);x.pop('request_hash',None);x['direction']=FINANCE_CATEGORIES[x['category']];return x

def audit(c,user,action,target_type='',target_id=None,details=None):
    actor=user or {}
    c.execute('INSERT INTO audit_events(at,actor_id,actor,role,action,target_type,target_id,details) VALUES(?,?,?,?,?,?,?,?)',(now(),actor.get('id'),actor.get('username',''),actor.get('role',''),action,target_type,target_id,json.dumps(details or {},ensure_ascii=False)))

def validate_order(d, settings, allowed_sizes=None, allowed_complements=None, allowed_extras=None, promotions=None, custom_catalog=False):
    allowed_sizes=SIZES if allowed_sizes is None else allowed_sizes
    allowed_complements=COMPLEMENTS if allowed_complements is None else allowed_complements
    allowed_extras=EXTRAS if allowed_extras is None else allowed_extras
    if not isinstance(d,dict): raise ValueError('Pedido inválido.')
    result = {k:text(d.get(k,''),label,req,limit) for k,label,req,limit in [('customer','Cliente',True,100),('phone','Telefone',True,40),('address','Endereço',True,300),('payment','Pagamento',True,40),('notes','Observações',False,500)]}
    if result['payment'] not in ['PIX','Dinheiro','Cartão de débito','Cartão de crédito']: raise ValueError('Forma de pagamento inválida.')
    delivery=money(d.get('delivery',0),'Taxa de entrega')
    discount=money(d.get('discount',0),'Desconto')
    items=d.get('items')
    if not isinstance(items,list) or not 1<=len(items)<=50: raise ValueError('Inclua entre 1 e 50 itens.')
    out=[]; subtotal=0
    for it in items:
        if not isinstance(it,dict) or it.get('size') not in allowed_sizes: raise ValueError('Produto ou tamanho inválido.')
        size=it['size']; qty=it.get('qty')
        if isinstance(qty,bool) or not isinstance(qty,int) or not 1<=qty<=100: raise ValueError('Quantidade inválida.')
        comps=it.get('complements',[]); extras=it.get('extras',[])
        for vals, allowed, label in [(comps,allowed_complements,'Complementos'),(extras,allowed_extras,'Adicionais')]:
            if not isinstance(vals,list) or any(x not in allowed for x in vals) or len(vals)!=len(set(vals)): raise ValueError(label+' inválidos ou repetidos.')
        price=settings['prices'][size];promo=None;promotion_id=it.get('promotion_id')
        if promotion_id is not None:
            if isinstance(promotion_id,bool) or not isinstance(promotion_id,int) or promotions is None:raise ValueError('Promoção inválida.')
            promo=next((p for p in promotions if p['id']==promotion_id),None)
            if not promo or promo['product']!=size:raise ValueError('Promoção indisponível para este produto.')
            price=promo['price']
        notes=text(it.get('notes',''),'Observação do item',False,300)
        fixed=bool(promo and promo.get('recipe_fixed'))
        if fixed:
            if set(comps)!=set(promo['complements']) or set(extras)!=set(promo['extras']) or notes:raise ValueError('A montagem desta promoção é fixa e não pode ser alterada.')
            comps=promo['complements'][:];extras=promo['extras'][:]
        elif len(comps)>settings['free_limits'][size]:raise ValueError('Limite de complementos gratuitos excedido para '+size+'.')
        if price is None: raise ValueError('Configure o preço do produto '+size+' antes de registrar.')
        ep=[]
        for e in extras:
            p=settings['extra_prices'][e]
            if p is None: raise ValueError('Configure o preço de '+e+'.')
            ep.append({'name':e,'price':0 if fixed else p})
        unit=price+sum(x['price'] for x in ep); subtotal+=unit*qty
        item={'size':size,'qty':qty,'complements':comps,'extras':ep,'notes':notes,'base_price':price,'unit_price':unit}
        if custom_catalog:item['product_name']=size
        if promo:item['promotion']=promo['name']
        out.append(item)
    if discount>subtotal+delivery: raise ValueError('Desconto maior que o total.')
    result.update({'items':out,'subtotal':subtotal,'delivery':delivery,'discount':discount,'total':subtotal+delivery-discount})
    return result

def whatsapp_menu(c):
    """Contexto do cardápio por link para o atendimento guiado do WhatsApp."""
    s=get_settings(c);m=get_menu_settings(c);view=public_menu(c)
    names=[x['name'] for x in view['sizes']];extras=[x['name'] for x in view['extras']]
    prices={'prices':{x['name']:x['price'] for x in view['sizes']},'free_limits':{x['name']:x['limit'] for x in view['sizes']},'extra_prices':{x['name']:x['price'] for x in view['extras']}}
    def validate(raw,settings):
        return validate_order(raw,settings,names,view['complements'],extras,[],view['custom_catalog'])
    return {'business':s['business'],'open':m['open'],'delivery':m['delivery'],'sizes':names,'complements':view['complements'],'extras':extras,'prices':prices,'validate':validate}

def must_change_password(c, user_id):
    return bool(user_id and c.execute('SELECT 1 FROM auth_must_change WHERE user_id=?',(user_id,)).fetchone())

def record_whatsapp_order(c, raw, key):
    menu=whatsapp_menu(c);obj=menu['validate'](raw,menu['prices']);obj['source']='WhatsApp'
    req='whatsapp:'+key;digest=hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False).encode()).hexdigest();t=now()
    row=c.execute('INSERT INTO orders(request_id,request_hash,created_at,updated_at,status,data) VALUES(?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id',(req,digest,t,t,STATUSES[0],json.dumps(obj,ensure_ascii=False))).fetchone()
    if not row:
        return c.execute('SELECT id FROM orders WHERE request_id=?',(req,)).fetchone()['id']
    oid=row['id'];c.execute('INSERT INTO history(order_id,at,previous,status) VALUES(?,?,?,?)',(oid,t,None,STATUSES[0]));audit(c,None,'PEDIDO_WHATSAPP_CRIADO','pedido',oid)
    return oid

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def send_response(self, code, message=None):
        self._response_started=True
        return super().send_response(code,message)
    def database_failure(self, mutation=False):
        # Uma falha no fechamento da conexão pode ocorrer depois de iniciada a resposta.
        # Nunca enviar uma segunda resposta HTTP; a operação pode ter sido gravada.
        if getattr(self,'_response_started',False):
            self.close_connection=True
            return
        msg='Falha no banco de dados. Consulte o histórico antes de reenviar.' if mutation else 'Falha no banco de dados. Tente novamente.'
        return self.send_json(503,{'error':msg})
    def end_headers(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()
    def send_json(self, status, value, cookie=None):
        body=json.dumps(value,ensure_ascii=False).encode('utf-8')
        self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store')
        if cookie is not None: self.send_header('Set-Cookie',cookie)
        self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
    def session_token(self):
        try:
            c=SimpleCookie();c.load(self.headers.get('Cookie',''));return c['zupi_session'].value if 'zupi_session' in c else ''
        except Exception: return ''
    def current_user(self,c):
        uid=auth.session_user_id(c,self.session_token())
        if not uid:return None
        row=c.execute('SELECT id,username,role,active FROM users WHERE id=?',(uid,)).fetchone()
        return dict(row) if row and row['active']==1 and row['role'] in auth.ROLES else None
    def deny_unless(self,c,roles):
        user=self.current_user(c)
        if not user:self.send_json(401,{'error':'Faça login para continuar.'});return None
        if must_change_password(c,user['id']) and urlparse(self.path).path not in ('/api/auth/change-password','/api/auth/logout'):
            self.send_json(403,{'code':'PASSWORD_CHANGE_REQUIRED','error':'Troque a senha temporária para continuar.'});return None
        if user['role'] not in roles:
            audit(c,user,'ACESSO_NEGADO','rota',None,{'rota':urlparse(self.path).path});c.commit()
            self.send_json(403,{'error':'Seu perfil não tem acesso a esta função.'});return None
        return user
    def body(self):
        size=int(self.headers.get('Content-Length','0'))
        if size<=0 or size>200000: raise ValueError('Tamanho de solicitação inválido.')
        data=json.loads(self.rfile.read(size).decode('utf-8'))
        if not isinstance(data,dict):raise ValueError('O corpo da solicitação deve ser um objeto JSON.')
        return data
    def hosted_request_allowed(self):
        if not HOSTED: return True
        # O proxy deve remover cabeçalhos fornecidos pelo cliente e bloquear acesso direto.
        return (self.headers.get_all('Host', []) == [PUBLIC_HOST] and
                self.headers.get_all('X-Forwarded-Proto', []) == ['https'])
    def allowed_origin(self):
        origins=self.headers.get_all('Origin', [])
        if HOSTED: return origins == [PUBLIC_ORIGIN]
        return not origins or (len(origins)==1 and origins[0] in ('http://127.0.0.1:'+str(PORT),'http://localhost:'+str(PORT)))
    def session_cookie(self, token, max_age=28800):
        return 'zupi_session='+token+'; HttpOnly; SameSite=Strict; Path=/; Max-Age='+str(max_age)+('; Secure' if HOSTED else '')
    def do_GET(self):
        self._response_started=False
        if not self.hosted_request_allowed(): return self.send_json(403,{'error':'Host ou protocolo não autorizado.'})
        try:
            return self.handle_get()
        except (sqlite3.Error, PostgreSQLError):
            return self.database_failure()
    def handle_whatsapp(self):
        if not WA['enabled']:return self.send_json(404,{'error':'Não encontrado.'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=whatsapp_connector.whatsapp_adapter.MAX_WEBHOOK_BYTES:raise ValueError('Tamanho inválido.')
            raw=self.rfile.read(size)
            events=whatsapp_connector.whatsapp_adapter.parse_signed_webhook(raw,self.headers.get('X-Hub-Signature-256',''),WA['app_secret'])
        except ValueError:
            return self.send_json(401,{'error':'Notificação não autenticada.'})
        try:
            with LOCK, connect() as c:
                whatsapp_connector.handle_events(c,events,WA,whatsapp_menu(c),record_whatsapp_order,now())
        except (sqlite3.Error, PostgreSQLError):
            return self.database_failure(mutation=True)
        # Envia as respostas antes de confirmar à Meta; um reenvio da notificação é ignorado pela deduplicação.
        try: whatsapp_connector.flush_outbox(connect,WA,now(),LOCK)
        except (sqlite3.Error, PostgreSQLError): pass
        self.send_json(200,{'ok':True})
    def handle_get(self):
        path=urlparse(self.path).path
        if path=='/api/whatsapp/webhook':
            challenge=whatsapp_connector.verify_subscription(parse_qs(urlparse(self.path).query),WA)
            if challenge is None:return self.send_json(403,{'error':'Verificação recusada.'})
            b=challenge.encode();self.send_response(200);self.send_header('Content-Type','text/plain; charset=utf-8');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        if path=='/api/auth/status':
            with LOCK, connect() as c:
                u=self.current_user(c);self.send_json(200,{'setup_required':not bool(c.execute('SELECT 1 FROM users LIMIT 1').fetchone()),'user':u,'must_change':must_change_password(c,u and u['id']),'demo':DEMO,'preview':HOSTED})
        elif path=='/api/users':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                self.send_json(200,{'users':[dict(x) for x in c.execute('SELECT id,username,role,active,created_at FROM users ORDER BY id').fetchall()]})
        elif path=='/api/state':
            with LOCK, connect() as c:
                user=self.deny_unless(c,auth.ROLES)
                if not user:return
                role=user['role'];settings=get_settings(c);rows=c.execute('SELECT * FROM orders ORDER BY id DESC').fetchall();orders=[order_out(c,r) for r in rows]
                if role=='Produção':
                    orders=[{**{k:o[k] for k in ('id','status','created_at','updated_at','customer','notes')},'items':[{'size':i['size'],'product_name':i.get('product_name'),'promotion':i.get('promotion'),'qty':i['qty'],'complements':i['complements'],'extras':[{'name':e['name']} for e in i['extras']],'notes':i['notes']} for i in o['items']]} for o in orders if o['status'] in ('CONFIRMADOS','EM PRODUÇÃO')]
                    settings={'delay_minutes':settings['delay_minutes']}
                elif role=='Entregador':
                    orders=[{k:o[k] for k in ('id','status','created_at','updated_at','customer','phone','address','notes')} for o in orders if o['status'] in ('PRONTOS','COM MOTOBOY')]
                    settings={}
                output={'demo':DEMO,'preview':HOSTED,'user':user,'settings':settings,'sizes':SIZES,'complements':COMPLEMENTS,'extras':EXTRAS,'statuses':STATUSES,'orders':orders}
                if role in ('Administrador','Atendente'):output['pricing_version']=pricing_version(c)
                if role=='Administrador':
                    catalog,custom=catalog_settings(c)
                    output.update({'menu_settings':get_menu_settings(c),'menu_catalog':catalog,'catalog_custom':custom,'integration_settings':get_integration_settings(c),'whatsapp_status':whatsapp_connector.status(WA,PUBLIC_ORIGIN)})
                self.send_json(200,output)
        elif path=='/api/finance':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                self.send_json(200,{'entries':[finance_out(x) for x in c.execute('SELECT * FROM finance_entries ORDER BY id DESC').fetchall()]})
        elif path=='/api/cash':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                self.send_json(200,cash.state(c))
        elif path=='/api/cash/shift':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                value=parse_qs(urlparse(self.path).query).get('id',[''])[0]
                if not re.fullmatch(r'[1-9][0-9]{0,15}',value):return self.send_json(400,{'error':'Caixa inválido.'})
                shift=c.execute('SELECT s.*,u.username AS opened_by_name FROM cash_shifts s JOIN users u ON u.id=s.opened_by WHERE s.id=?',(int(value),)).fetchone()
                if not shift:return self.send_json(404,{'error':'Caixa não encontrado.'})
                self.send_json(200,cash.shift_summary(c,shift))
        elif path=='/api/audit':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                self.send_json(200,{'events':[dict(x) for x in c.execute('SELECT * FROM audit_events ORDER BY id DESC LIMIT 500').fetchall()]})
        elif path=='/api/fiscal':
            with LOCK, connect() as c:
                if not self.deny_unless(c,('Administrador',)):return
                self.send_json(200,{'emission_active':False,'items':[dict(x) for x in c.execute('SELECT f.order_id,f.created_at,f.status,o.status AS order_status FROM fiscal_queue f JOIN orders o ON o.id=f.order_id ORDER BY f.id DESC LIMIT 500').fetchall()]})
        elif path=='/api/menu':
            with LOCK, connect() as c:
                self.send_json(200,public_menu(c))
        elif path in ['/', '/index.html', '/cardapio', '/menu.html', '/menu.js', '/app.js', '/style.css', '/logo-zupi.png']:
            name='index.html' if path=='/' else ('menu.html' if path=='/cardapio' else path[1:])
            p=ROOT/name
            b=p.read_bytes(); self.send_response(200); self.send_header('Content-Type',{'html':'text/html; charset=utf-8','js':'text/javascript; charset=utf-8','css':'text/css; charset=utf-8','png':'image/png'}[name.rsplit('.',1)[1]]); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        else: self.send_json(404,{'error':'Não encontrado.'})
    def do_POST(self):
        self._response_started=False
        if not self.hosted_request_allowed(): return self.send_json(403,{'error':'Host ou protocolo não autorizado.'})
        if HOSTED and urlparse(self.path).path=='/api/auth/bootstrap': return self.send_json(403,{'error':'Inicialização administrativa somente por terminal privado.'})
        if urlparse(self.path).path=='/api/whatsapp/webhook': return self.handle_whatsapp()
        if not self.allowed_origin(): return self.send_json(403,{'error':'Origem não autorizada.'})
        content_type=self.headers.get('Content-Type','').split(';',1)[0].strip().lower()
        if content_type!='application/json':return self.send_json(415,{'error':'A solicitação deve usar application/json.'})
        try:
            d=self.body(); path=urlparse(self.path).path
            with LOCK, connect() as c:
                if path in ('/api/cash/open','/api/cash/movement','/api/cash/reverse','/api/cash/close'):
                    lock_cash(c)
                # Serializa operações de autenticação e alteração de usuário também entre processos.
                if path in ('/api/auth/bootstrap','/api/auth/login','/api/auth/logout','/api/users/update','/api/auth/change-password'):
                    lock_bootstrap(c)
                if path=='/api/auth/bootstrap':
                    if c.execute('SELECT 1 FROM users LIMIT 1').fetchone():return self.send_json(403,{'error':'A configuração inicial já foi concluída.'})
                    name=auth.username(d.get('username')); hashed=auth.password_hash(d.get('password'));t=now()
                    row=c.execute('INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?) RETURNING id',(name,hashed,'Administrador',1,t)).fetchone()
                    audit(c,{'id':row['id'],'username':name,'role':'Administrador'},'ADMIN_INICIAL_CRIADO','usuario',row['id'])
                    token=auth.new_session(c,row['id']);c.commit()
                    return self.send_json(201,{'user':{'id':row['id'],'username':name,'role':'Administrador'}},self.session_cookie(token))
                if path=='/api/auth/login':
                    try:name=auth.username(d.get('username'))
                    except ValueError:name=''
                    row=c.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
                    if not auth.allow_login(c,row['id'] if row else None):
                        audit(c,None,'LOGIN_BLOQUEADO','acesso');c.commit()
                        return self.send_json(429,{'error':'Muitas tentativas. Aguarde alguns minutos.'})
                    if not row or row['active']!=1 or not auth.check_password(d.get('password'),row['password_hash']):
                        audit(c,{'username':name},'LOGIN_NEGADO','acesso');c.commit()
                        return self.send_json(401,{'error':'Usuário ou senha inválidos.'})
                    logged={'id':row['id'],'username':row['username'],'role':row['role']}
                    audit(c,logged,'LOGIN','acesso');token=auth.new_session(c,row['id']);c.commit()
                    return self.send_json(200,{'user':logged,'must_change':must_change_password(c,row['id'])},self.session_cookie(token))
                if path!='/api/menu/orders':
                    roles={'/api/auth/logout':auth.ROLES,'/api/auth/change-password':auth.ROLES,'/api/status':auth.ROLES,'/api/orders':('Administrador','Atendente'),'/api/demo-guided/start':('Administrador','Atendente'),'/api/demo-guided/step':('Administrador','Atendente')}.get(path,('Administrador',))
                    user=self.deny_unless(c,roles)
                    if not user:return
                if path=='/api/auth/logout':
                    audit(c,user,'LOGOUT','acesso');auth.sign_out(c,self.session_token());c.commit()
                    return self.send_json(200,{'ok':True},self.session_cookie('',0))
                if path=='/api/auth/change-password':
                    current=d.get('current_password');new=d.get('new_password')
                    if not isinstance(new,str) or not 12<=len(new)<=128: raise ValueError('A nova senha precisa ter de 12 a 128 caracteres.')
                    if not auth.allow_login(c,user['id']):
                        c.commit();return self.send_json(429,{'error':'Muitas tentativas. Aguarde alguns minutos.'})
                    row=c.execute('SELECT password_hash FROM users WHERE id=?',(user['id'],)).fetchone()
                    if not auth.check_password(current,row['password_hash']):
                        audit(c,user,'SENHA_NEGADA','acesso');c.commit()
                        return self.send_json(403,{'error':'A senha atual não confere.'})
                    if auth.check_password(new,row['password_hash']): raise ValueError('A nova senha deve ser diferente da atual.')
                    c.execute('UPDATE users SET password_hash=? WHERE id=?',(auth.password_hash(new),user['id']))
                    c.execute('DELETE FROM auth_must_change WHERE user_id=?',(user['id'],))
                    auth.revoke_user_sessions(c,user['id']);token=auth.new_session(c,user['id'])
                    audit(c,user,'SENHA_ALTERADA','acesso');c.commit()
                    return self.send_json(200,{'ok':True,'user':user},self.session_cookie(token))
                if path in ('/api/cash/open','/api/cash/movement','/api/cash/reverse','/api/cash/close'):
                    if isinstance(d.get('initiator_id'),bool) or d.get('initiator_id')!=user['id']:
                        audit(c,user,'ACESSO_NEGADO','caixa',None,{'acao':'reenvio_por_usuario_diferente'});c.commit()
                        return self.send_json(403,{'error':'Entre com o usuário que iniciou esta operação para reenviá-la.'})
                    fn={'/api/cash/open':cash.open_shift,'/api/cash/movement':cash.movement,'/api/cash/reverse':cash.reverse,'/api/cash/close':cash.close_shift}[path]
                    result,created=fn(c,user,d,now(),audit);c.commit()
                    return self.send_json(201 if created else 200,result)
                if path=='/api/users':
                    name=auth.username(d.get('username'));role=d.get('role')
                    if role not in auth.ROLES:raise ValueError('Perfil inválido.')
                    if c.execute('SELECT 1 FROM users WHERE username=?',(name,)).fetchone():return self.send_json(409,{'error':'Usuário já cadastrado.'})
                    hashed=auth.password_hash(d.get('password'));t=now()
                    row=c.execute('INSERT INTO users(username,password_hash,role,active,created_at) VALUES(?,?,?,?,?) ON CONFLICT(username) DO NOTHING RETURNING id',(name,hashed,role,1,t)).fetchone()
                    if not row:return self.send_json(409,{'error':'Usuário já cadastrado.'})
                    audit(c,user,'USUARIO_CRIADO','usuario',row['id'],{'perfil':role});c.commit();return self.send_json(201,{'id':row['id'],'username':name,'role':role,'active':1,'created_at':t})
                if path=='/api/users/update':
                    uid=d.get('id');role=d.get('role');active=d.get('active')
                    if isinstance(uid,bool) or not isinstance(uid,int) or role not in auth.ROLES or not isinstance(active,bool):raise ValueError('Dados de usuário inválidos.')
                    row=c.execute('SELECT * FROM users WHERE id=?'+(' FOR UPDATE' if DATABASE_URL else ''),(uid,)).fetchone()
                    if not row:return self.send_json(404,{'error':'Usuário não encontrado.'})
                    if uid==user['id'] and (not active or role!='Administrador'):raise ValueError('Você não pode bloquear ou rebaixar seu próprio acesso.')
                    if row['role']=='Administrador' and row['active']==1 and (not active or role!='Administrador'):
                        count=c.execute("SELECT COUNT(*) AS total FROM users WHERE role='Administrador' AND active=1").fetchone()['total']
                        if count<=1:raise ValueError('É necessário manter ao menos um administrador ativo.')
                    c.execute('UPDATE users SET role=?,active=? WHERE id=?',(role,1 if active else 0,uid))
                    if row['role']!=role or bool(row['active'])!=active:
                        audit(c,user,'USUARIO_ALTERADO','usuario',uid,{'perfil_anterior':row['role'],'perfil_novo':role,'ativo_anterior':bool(row['active']),'ativo_novo':active})
                    if row['role']!=role or bool(row['active'])!=active:auth.revoke_user_sessions(c,uid)
                    c.commit()
                    return self.send_json(200,dict(c.execute('SELECT id,username,role,active,created_at FROM users WHERE id=?',(uid,)).fetchone()))
                if path=='/api/demo-guided/start':
                    if not DEMO: return self.send_json(404,{'error':'Disponível apenas na demonstração.'})
                    session=guided.start(text(d.get('phone'), 'Telefone',True,40), money(d.get('delivery'), 'Taxa de entrega'))
                    sid=uuid.uuid4().hex
                    c.execute('INSERT INTO demo_guided_sessions(id,state,created_at) VALUES(?,?,?)',(sid,json.dumps(session,ensure_ascii=False),now())); c.commit()
                    return self.send_json(201,{'session_id':sid,'result':{'stage':'name','message':'Informe o nome do cliente fictício.'}})
                if path=='/api/demo-guided/step':
                    if not DEMO: return self.send_json(404,{'error':'Disponível apenas na demonstração.'})
                    sid=text(d.get('session_id'), 'Conversa',True,100); eid=text(d.get('event_id'), 'Evento',True,100)
                    answer=text(d.get('answer'), 'Resposta',True,300)
                    digest=hashlib.sha256(answer.encode()).hexdigest()
                    previous=c.execute('SELECT * FROM demo_guided_events WHERE session_id=? AND event_id=?',(sid,eid)).fetchone()
                    if previous:
                        if previous['answer_hash']!=digest: return self.send_json(409,{'error':'Identificador de evento reutilizado com outra resposta.'})
                        return self.send_json(200,json.loads(previous['response']))
                    row=c.execute('SELECT * FROM demo_guided_sessions WHERE id=?',(sid,)).fetchone()
                    if not row: return self.send_json(404,{'error':'Conversa não encontrada.'})
                    state,result=guided.step(json.loads(row['state']),answer,get_settings(c),SIZES,COMPLEMENTS,EXTRAS,validate_order)
                    if result['stage']=='confirmed':
                        raw=result.pop('raw_order'); obj=validate_order(raw,get_settings(c)); t=now()
                        req='guided-demo:'+sid; hashed=hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                        inserted=c.execute('INSERT INTO orders(request_id,request_hash,created_at,updated_at,status,data) VALUES(?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id',(req,hashed,t,t,STATUSES[0],json.dumps(obj,ensure_ascii=False))).fetchone()
                        if not inserted: raise ValueError('Conversa já registrada; consulte o histórico.')
                        oid=inserted['id']; c.execute('INSERT INTO history(order_id,at,previous,status) VALUES(?,?,?,?)',(oid,t,None,STATUSES[0])); result['order_id']=oid
                        result['message']='Pedido fictício registrado na demonstração.'
                    output={'session_id':sid,'result':result}
                    c.execute('UPDATE demo_guided_sessions SET state=? WHERE id=?',(json.dumps(state,ensure_ascii=False),sid))
                    c.execute('INSERT INTO demo_guided_events(session_id,event_id,answer_hash,response) VALUES(?,?,?,?)',(sid,eid,digest,json.dumps(output,ensure_ascii=False))); c.commit()
                    return self.send_json(200,output)
                if path=='/api/finance/entries':
                    if 'initiator_id' in d and (type(d['initiator_id']) is not int or d['initiator_id']!=user['id']):return self.send_json(403,{'error':'Entre com o usuário que iniciou esta operação.'})
                    key=text(d.get('request_id'),'Identificador da solicitação',True,100); raw=d.get('entry')
                    digest=hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                    previous=c.execute('SELECT * FROM finance_entries WHERE request_id=?',(key,)).fetchone()
                    if previous:
                        if previous['request_hash']!=digest: return self.send_json(409,{'error':'Identificador já usado para outro lançamento.'})
                        return self.send_json(200,finance_out(previous))
                    entry=validate_finance(raw);t=now(); settled=entry['event_date']+'T12:00:00-03:00' if entry['status']=='PAGO' else None
                    row=c.execute('INSERT INTO finance_entries(request_id,request_hash,created_at,event_date,category,amount,description,method,status,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id',(key,digest,t,entry['event_date'],entry['category'],entry['amount'],entry['description'],entry['method'],entry['status'],settled)).fetchone()
                    if not row:
                        previous=c.execute('SELECT * FROM finance_entries WHERE request_id=?',(key,)).fetchone()
                        if previous['request_hash']!=digest:return self.send_json(409,{'error':'Identificador já usado para outro lançamento.'})
                        return self.send_json(200,finance_out(previous))
                    oid=row['id'];c.execute('INSERT INTO finance_history(entry_id,at,status) VALUES(?,?,?)',(oid,t,entry['status']))
                    audit(c,user,'FINANCEIRO_CRIADO','lancamento',oid,{'categoria':entry['category'],'valor_centavos':entry['amount'],'situacao':entry['status']});c.commit()
                    return self.send_json(201,finance_out(c.execute('SELECT * FROM finance_entries WHERE id=?',(oid,)).fetchone()))
                if path=='/api/finance/settle':
                    oid=d.get('id')
                    if isinstance(oid,bool) or not isinstance(oid,int):raise ValueError('Lançamento inválido.')
                    row=c.execute('SELECT * FROM finance_entries WHERE id=?'+(' FOR UPDATE' if DATABASE_URL else ''),(oid,)).fetchone()
                    if not row:return self.send_json(404,{'error':'Lançamento não encontrado.'})
                    if row['status']=='PENDENTE':
                        t=now();c.execute('UPDATE finance_entries SET status=?,settled_at=? WHERE id=?',('PAGO',t,oid));c.execute('INSERT INTO finance_history(entry_id,at,status) VALUES(?,?,?)',(oid,t,'PAGO'));audit(c,user,'FINANCEIRO_QUITADO','lancamento',oid);c.commit()
                    return self.send_json(200,finance_out(c.execute('SELECT * FROM finance_entries WHERE id=?',(oid,)).fetchone()))
                if path=='/api/menu-settings':
                    menu=validate_menu_settings(d)
                    if menu['open']:
                        cat,custom=catalog_settings(c)
                        if custom:
                            if not any(x['enabled'] and x['price'] is not None for x in cat['products']):raise ValueError('Ative ao menos um produto com preço no editor de cardápio.')
                        else:
                            s=get_settings(c)
                            if not menu['enabled_sizes'] or any(s['prices'][x] is None for x in menu['enabled_sizes']): raise ValueError('Ative ao menos um tamanho e configure os preços antes de abrir.')
                    c.execute('UPDATE menu_settings SET data=? WHERE id=1',(json.dumps(menu,ensure_ascii=False),)); audit(c,user,'CARDAPIO_ALTERADO','configuracao');c.commit()
                    return self.send_json(200,menu)
                if path=='/api/catalog':
                    cat=validate_catalog(d)
                    if get_menu_settings(c)['open'] and not any(p['enabled'] and p['price'] is not None for p in cat['products']):raise ValueError('Feche o cardápio ou mantenha ao menos um produto ativo.')
                    c.execute('UPDATE catalog_settings SET data=? WHERE id=1',(json.dumps(cat,ensure_ascii=False),));audit(c,user,'CATALOGO_ALTERADO','configuracao');c.commit()
                    return self.send_json(200,cat)
                if path=='/api/menu/orders':
                    key=text(d.get('request_id'), 'Identificador da solicitação',True,100)
                    payload=d.get('order')
                    if not isinstance(payload,dict): raise ValueError('Pedido inválido.')
                    digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                    req='menu:'+key
                    previous=c.execute('SELECT * FROM orders WHERE request_id=?',(req,)).fetchone()
                    if previous:
                        if json.loads(previous['data']).get('source')!='Cardápio por link' or previous['request_hash']!=digest: return self.send_json(409,{'error':'Identificador já usado com outro pedido.'})
                        old=order_out(c,previous); return self.send_json(200,{k:old[k] for k in ('id','created_at','total','status')})
                    m=get_menu_settings(c)
                    if not m['open'] or m['delivery'] is None: raise ValueError('O cardápio está fechado no momento.')
                    view=public_menu(c)
                    if d.get('catalog_version')!=view['version']: return self.send_json(409,{'code':'PRICE_CHANGED','error':'O cardápio ou os preços mudaram. Atualize e confira antes de enviar.'})
                    its=payload.get('items');names=[x['name'] for x in view['sizes']]
                    if not isinstance(its,list) or any(not isinstance(x,dict) or x.get('size') not in names for x in its): raise ValueError('Um dos produtos não está disponível.')
                    raw={k:payload.get(k,'') for k in ('customer','phone','address','payment','notes')}
                    raw.update({'items':its,'delivery':m['delivery'],'discount':0})
                    menu_prices={'prices':{x['name']:x['price'] for x in view['sizes']},'free_limits':{x['name']:x['limit'] for x in view['sizes']},'extra_prices':{x['name']:x['price'] for x in view['extras']}}
                    obj=validate_order(raw,menu_prices,names,view['complements'],list(menu_prices['extra_prices']),view['promotions'],view['custom_catalog']); obj['source']='Cardápio por link'
                    t=now();cur=c.execute('INSERT INTO orders(request_id,request_hash,created_at,updated_at,status,data) VALUES(?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id',(req,digest,t,t,STATUSES[0],json.dumps(obj,ensure_ascii=False)))
                    inserted=cur.fetchone()
                    if not inserted:
                        previous=c.execute('SELECT * FROM orders WHERE request_id=?',(req,)).fetchone()
                        if json.loads(previous['data']).get('source')!='Cardápio por link' or previous['request_hash']!=digest: return self.send_json(409,{'error':'Identificador já usado com outro pedido.'})
                        old=order_out(c,previous);return self.send_json(200,{k:old[k] for k in ('id','created_at','total','status')})
                    oid=inserted['id'];c.execute('INSERT INTO history(order_id,at,previous,status) VALUES(?,?,?,?)',(oid,t,None,STATUSES[0]));audit(c,None,'PEDIDO_CARDAPIO_CRIADO','pedido',oid);c.commit()
                    return self.send_json(201,{'id':oid,'created_at':t,'total':obj['total'],'status':STATUSES[0]})
                if path=='/api/integration-settings':
                    refs=validate_integration_settings(d)
                    c.execute('UPDATE integration_settings SET data=? WHERE id=1',(json.dumps(refs,ensure_ascii=False),)); audit(c,user,'INTEGRACAO_ALTERADA','configuracao');c.commit()
                    return self.send_json(200,refs)
                if path=='/api/settings':
                    settings=validate_settings(d); c.execute('UPDATE settings SET data=? WHERE id=1',(json.dumps(settings,ensure_ascii=False),)); audit(c,user,'CONFIGURACAO_ALTERADA','configuracao');c.commit(); return self.send_json(200,settings)
                if path=='/api/orders':
                    if 'initiator_id' in d and (type(d['initiator_id']) is not int or d['initiator_id']!=user['id']):return self.send_json(403,{'error':'Entre com o usuário que iniciou esta operação.'})
                    key=text(d.get('request_id'), 'Identificador da solicitação',True,100)
                    if key.startswith(('menu:','guided-demo:')):return self.send_json(409,{'error':'Identificador reservado para outra origem; confira o histórico antes de tentar novamente.'})
                    payload=d.get('order'); digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                    old=c.execute('SELECT * FROM orders WHERE request_id=?',(key,)).fetchone()
                    if old:
                        if old['request_hash']!=digest: return self.send_json(409,{'error':'Identificador já usado com outro pedido.'})
                        return self.send_json(200,order_out(c,old))
                    if d.get('pricing_version')!=pricing_version(c): return self.send_json(409,{'code':'PRICE_CHANGED','error':'Os preços ou limites mudaram. Atualize a tela e confira o pedido antes de registrar.'})
                    obj=validate_order(payload,get_settings(c)); t=now()
                    cur=c.execute('INSERT INTO orders(request_id,request_hash,created_at,updated_at,status,data) VALUES(?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING RETURNING id',(key,digest,t,t,STATUSES[0],json.dumps(obj,ensure_ascii=False)))
                    inserted=cur.fetchone()
                    if not inserted:
                        existing=c.execute('SELECT * FROM orders WHERE request_id=?',(key,)).fetchone()
                        if existing['request_hash']!=digest: return self.send_json(409,{'error':'Identificador já usado com outro pedido.'})
                        return self.send_json(200,order_out(c,existing))
                    oid=inserted['id']; c.execute('INSERT INTO history(order_id,at,previous,status) VALUES(?,?,?,?)',(oid,t,None,STATUSES[0]));audit(c,user,'PEDIDO_CRIADO','pedido',oid);c.commit()
                    return self.send_json(201,order_out(c,c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()))
                if path=='/api/status':
                    oid=d.get('id'); status=d.get('status');expected=d.get('expected_status')
                    if isinstance(oid,bool) or not isinstance(oid,int) or status not in STATUSES or expected not in STATUSES: raise ValueError('Pedido ou status inválido.')
                    r=c.execute('SELECT * FROM orders WHERE id=?' + (' FOR UPDATE' if DATABASE_URL else ''),(oid,)).fetchone()
                    if not r: return self.send_json(404,{'error':'Pedido não encontrado.'})
                    if r['status']!=expected: return self.send_json(409,{'error':'O pedido mudou em outra tela. Atualize antes de alterar novamente.'})
                    if status=='COM MOTOBOY' and r['status']!=status and not DEMO:return self.send_json(409,{'error':'Saída bloqueada: emissão fiscal ainda não está configurada ou homologada. Confirme o documento aplicável antes da circulação.'})
                    if r['status'] in ('ENTREGUES','CANCELADOS') and status!=r['status']: raise ValueError('Pedidos entregues ou cancelados não podem ser alterados nesta fase.')
                    if status!=r['status'] and status!='CANCELADOS' and (STATUSES.index(r['status'])+1>=STATUSES.index('CANCELADOS') or STATUSES[STATUSES.index(r['status'])+1]!=status): raise ValueError('Avance apenas para a próxima etapa do pedido.')
                    if user['role']=='Produção' and (r['status'],status) not in [('CONFIRMADOS','EM PRODUÇÃO'),('EM PRODUÇÃO','PRONTOS')]:
                        audit(c,user,'ACESSO_NEGADO','pedido',oid,{'acao':'status','destino':status});c.commit();return self.send_json(403,{'error':'Transição não permitida para produção.'})
                    if user['role']=='Entregador' and (r['status'],status) not in [('PRONTOS','COM MOTOBOY'),('COM MOTOBOY','ENTREGUES')]:
                        audit(c,user,'ACESSO_NEGADO','pedido',oid,{'acao':'status','destino':status});c.commit();return self.send_json(403,{'error':'Transição não permitida para entregador.'})
                    if r['status'] != status:
                        t=now(); c.execute('UPDATE orders SET status=?,updated_at=? WHERE id=?',(status,t,oid)); c.execute('INSERT INTO history(order_id,at,previous,status) VALUES(?,?,?,?)',(oid,t,r['status'],status))
                        audit(c,user,'PEDIDO_STATUS','pedido',oid,{'anterior':r['status'],'novo':status})
                        if status=='COM MOTOBOY':c.execute('INSERT INTO fiscal_queue(order_id,created_at,status) VALUES(?,?,?) ON CONFLICT(order_id) DO NOTHING',(oid,t,'NAO_EMITIDO_CONFIGURACAO_PENDENTE'))
                        c.commit()
                    latest=c.execute('SELECT id,status,updated_at FROM orders WHERE id=?',(oid,)).fetchone()
                    return self.send_json(200,dict(latest))
                return self.send_json(404,{'error':'Não encontrado.'})
        except cash.Conflict as e: return self.send_json(409,{'error':str(e)})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as e: return self.send_json(400,{'error':str(e) or 'Dados inválidos.'})
        except (sqlite3.Error, PostgreSQLError): return self.database_failure(mutation=True)

def main():
    global DB, DEMO, PORT, DATABASE_URL, HOSTED, PUBLIC_ORIGIN, PUBLIC_HOST, WA
    p=argparse.ArgumentParser(); p.add_argument('--demo',action='store_true'); p.add_argument('--port',type=int); p.add_argument('--db',help=argparse.SUPPRESS); p.add_argument('--init-admin',action='store_true',help='Inicializa administrador por terminal privado'); a=p.parse_args()
    mode=os.environ.get('ZUPI_HOSTED','0')
    if mode not in ('0','1'): p.error('ZUPI_HOSTED deve ser 0 ou 1.')
    HOSTED=mode=='1'; DEMO=a.demo
    env_port=os.environ.get('PORT')
    if env_port is not None and not HOSTED: p.error('PORT requer ZUPI_HOSTED=1 para evitar configuração ambígua.')
    if HOSTED:
        if DEMO: p.error('Modo hospedado não permite demonstração.')
        try: PUBLIC_ORIGIN,PUBLIC_HOST=validate_public_origin(os.environ.get('ZUPI_PUBLIC_ORIGIN',''))
        except ValueError as e: p.error(str(e))
        if env_port is None or not re.fullmatch(r'[0-9]{1,5}',env_port): p.error('Modo hospedado requer PORT numérica.')
        PORT=int(env_port)
        if a.port is not None and a.port!=PORT: p.error('--port deve coincidir com PORT no modo hospedado.')
    else: PORT=a.port if a.port is not None else 8765
    if not 1<=PORT<=65535: p.error('Porta fora do intervalo permitido.')
    DATABASE_URL=os.environ.get('DATABASE_URL','').strip()
    if DEMO and DATABASE_URL: p.error('Demonstração requer banco isolado; desative DATABASE_URL ou use outro ambiente.')
    if DATABASE_URL and not DATABASE_URL.startswith(('postgresql://','postgres://')): p.error('DATABASE_URL deve apontar para PostgreSQL.')
    if HOSTED and not DATABASE_URL: p.error('Modo hospedado requer PostgreSQL configurado.')
    if a.init_admin and not sys.stdin.isatty(): p.error('Inicialização administrativa requer terminal privado interativo.')
    data=ROOT/'dados'; data.mkdir(exist_ok=True)
    DB=Path(a.db) if a.db else data/('zupi-demo.sqlite3' if DEMO else 'zupi.sqlite3')
    WA=whatsapp_connector.config() if HOSTED else whatsapp_connector.config({})
    setup()
    if a.init_admin:
        try:
            name=input('Usuário administrador: ')
            with warnings.catch_warnings():
                warnings.simplefilter('error',getpass.GetPassWarning)
                password=getpass.getpass('Senha: ')
                confirmation=getpass.getpass('Confirme a senha: ')
            if password!=confirmation: raise ValueError('As senhas não coincidem.')
            initialize_admin(name,password)
            print('Administrador inicial criado. Faça login na aplicação.')
        except (ValueError, EOFError, KeyboardInterrupt, getpass.GetPassWarning) as e:
            p.exit(1, 'Inicialização não concluída: '+str(e)+'\n')
        return
    server=ThreadingHTTPServer(('0.0.0.0' if HOSTED else '127.0.0.1',PORT),Handler)
    print('ZUPI '+('DEMONSTRAÇÃO' if DEMO else 'REAL')+(' hospedado' if HOSTED else ' em http://127.0.0.1:'+str(PORT)),flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()

if __name__=='__main__': main()
