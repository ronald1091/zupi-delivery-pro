"""Caixa local de demonstração: valores em centavos, sem conciliação bancária."""
import hashlib
import json

METHODS=('Dinheiro','PIX','Cartão de débito','Cartão de crédito','Outro')
KINDS=('RECEBIMENTO','REFORCO','SANGRIA','PAGAMENTO')

class Conflict(ValueError):
    pass

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def amount(v,allow_zero=False):
    if isinstance(v,bool) or not isinstance(v,int) or v<(0 if allow_zero else 1) or v>100000000:
        raise ValueError('Informe um valor válido em centavos.')
    return v

def short(v,label,required=True,maxlen=200):
    if not isinstance(v,str) or len(v)>maxlen or (required and not v.strip()):raise ValueError(label+' inválido ou ausente.')
    return v.strip()

def key(d):return short(d.get('request_id'),'Identificador da solicitação',True,100)

def shift_summary(c,shift):
    moves=[dict(x) for x in c.execute('SELECT m.id,m.created_at,m.kind,m.method,m.amount,m.description,m.order_id,u.username AS actor,CASE WHEN r.id IS NULL THEN 0 ELSE 1 END AS reversed FROM cash_movements m JOIN users u ON u.id=m.user_id LEFT JOIN cash_reversals r ON r.original_id=m.id WHERE m.shift_id=?',(shift['id'],)).fetchall()]
    for m in moves:m['sign']=1
    adjustments=[dict(x) for x in c.execute('SELECT r.id,r.created_at,m.kind,m.method,m.amount,r.reason AS description,m.order_id,u.username AS actor,r.original_id FROM cash_reversals r JOIN cash_movements m ON m.id=r.original_id JOIN users u ON u.id=r.user_id WHERE r.shift_id=?',(shift['id'],)).fetchall()]
    for x in adjustments:x['sign']=-1;x['reversed']=0
    receipts={m:0 for m in METHODS};reinforcement=withdrawal=expense=0
    for m in moves+adjustments:
        value=m['sign']*m['amount']
        if m['kind']=='RECEBIMENTO':receipts[m['method']]+=value
        elif m['kind']=='REFORCO':reinforcement+=value
        elif m['kind']=='SANGRIA':withdrawal+=value
        elif m['kind']=='PAGAMENTO':expense+=value
    expected=shift['opening_amount']+receipts['Dinheiro']+reinforcement-withdrawal-expense
    moves=sorted(moves+adjustments,key=lambda x:(x['created_at'],x['id']),reverse=True)
    public=dict(shift)
    for field in ('open_request','open_hash','close_request','close_hash'):public.pop(field,None)
    return {'shift':public,'movements':moves,'receipts':receipts,'reinforcement':reinforcement,'withdrawal':withdrawal,'expense':expense,'expected_cash':expected}

def state(c):
    current=c.execute("SELECT s.*,u.username AS opened_by_name FROM cash_shifts s JOIN users u ON u.id=s.opened_by WHERE s.status='ABERTO' ORDER BY s.id DESC LIMIT 1").fetchone()
    history=[dict(x) for x in c.execute("SELECT s.id,s.opened_at,s.closed_at,s.status,s.opening_amount,s.expected_cash,s.counted_cash,s.difference,s.close_reason,u.username AS opened_by_name,v.username AS closed_by_name FROM cash_shifts s JOIN users u ON u.id=s.opened_by LEFT JOIN users v ON v.id=s.closed_by WHERE s.status='FECHADO' ORDER BY s.id DESC LIMIT 50").fetchall()]
    return {'current':shift_summary(c,current) if current else None,'history':history}

def open_shift(c,user,d,now,audit):
    request=key(d);opening=amount(d.get('opening_amount'),True);h=digest({'opening_amount':opening})
    old=c.execute('SELECT * FROM cash_shifts WHERE open_request=?',(request,)).fetchone()
    if old:
        if old['open_hash']!=h:raise Conflict('Identificador já usado com outros dados de abertura.')
        return shift_summary(c,old),False
    if c.execute("SELECT id FROM cash_shifts WHERE status='ABERTO'").fetchone():raise Conflict('Já existe um caixa aberto. Feche-o antes de abrir outro.')
    row=c.execute("INSERT INTO cash_shifts(open_request,open_hash,opened_at,opened_by,status,opening_amount) VALUES(?,?,?,?,'ABERTO',?) ON CONFLICT DO NOTHING RETURNING id",(request,h,now,user['id'],opening)).fetchone()
    if not row:raise Conflict('Não foi possível abrir o caixa: verifique se outro operador já abriu.')
    audit(c,user,'CAIXA_ABERTO','caixa',row['id'],{'abertura_centavos':opening})
    return shift_summary(c,c.execute('SELECT * FROM cash_shifts WHERE id=?',(row['id'],)).fetchone()),True

def movement(c,user,d,now,audit):
    request=key(d);shift_id=d.get('shift_id');kind=d.get('kind');method=d.get('method');value=amount(d.get('amount'));description=short(d.get('description'),'Descrição')
    if isinstance(shift_id,bool) or not isinstance(shift_id,int):raise ValueError('Caixa inválido.')
    if kind not in KINDS or method not in METHODS:raise ValueError('Tipo ou forma de pagamento inválida.')
    if kind!='RECEBIMENTO' and method!='Dinheiro':raise ValueError('Reforços, sangrias e pagamentos deste caixa são em dinheiro.')
    order_id=d.get('order_id')
    if order_id is not None and (isinstance(order_id,bool) or not isinstance(order_id,int) or order_id<1 or kind!='RECEBIMENTO'):raise ValueError('Pedido vinculado inválido.')
    h=digest({'shift_id':shift_id,'kind':kind,'method':method,'amount':value,'description':description,'order_id':order_id})
    old=c.execute('SELECT * FROM cash_movements WHERE request_id=?',(request,)).fetchone()
    if old:
        if old['request_hash']!=h:raise Conflict('Identificador já usado para outra movimentação.')
        return {'id':old['id']},False
    shift=c.execute('SELECT * FROM cash_shifts WHERE id=?',(shift_id,)).fetchone()
    if not shift or shift['status']!='ABERTO':raise Conflict('Caixa fechado ou inexistente. Atualize a tela.')
    if kind in ('SANGRIA','PAGAMENTO') and value>shift_summary(c,shift)['expected_cash']:raise ValueError('O valor supera o saldo esperado em dinheiro do caixa.')
    if order_id is not None:
        order=c.execute('SELECT status,data FROM orders WHERE id=?',(order_id,)).fetchone()
        if not order or order['status']=='CANCELADOS':raise ValueError('Pedido inexistente ou cancelado.')
        if json.loads(order['data'])['total']!=value:raise ValueError('O valor deve ser igual ao total do pedido; pagamentos parciais ainda não são suportados.')
        if c.execute('SELECT 1 FROM cash_movements WHERE order_id=?',(order_id,)).fetchone():raise Conflict('Este pedido já possui um recebimento vinculado no caixa.')
    row=c.execute('INSERT INTO cash_movements(shift_id,request_id,request_hash,created_at,user_id,kind,method,amount,description,order_id) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id',(shift_id,request,h,now,user['id'],kind,method,value,description,order_id)).fetchone()
    if not row:raise Conflict('Movimentação já registrada ou pedido já vinculado. Atualize o caixa.')
    audit(c,user,'CAIXA_MOVIMENTO','caixa',shift_id,{'movimento_id':row['id'],'tipo':kind,'forma':method,'valor_centavos':value,'pedido_id':order_id})
    return {'id':row['id']},True

def reverse(c,user,d,now,audit):
    request=key(d);shift_id=d.get('shift_id');original_id=d.get('original_id');reason=short(d.get('reason'),'Motivo do estorno',True,300)
    if isinstance(shift_id,bool) or not isinstance(shift_id,int) or isinstance(original_id,bool) or not isinstance(original_id,int):raise ValueError('Caixa ou movimento inválido.')
    h=digest({'shift_id':shift_id,'original_id':original_id,'reason':reason})
    old=c.execute('SELECT * FROM cash_reversals WHERE request_id=?',(request,)).fetchone()
    if old:
        if old['request_hash']!=h:raise Conflict('Identificador já usado para outro estorno.')
        return {'id':old['id']},False
    shift=c.execute('SELECT * FROM cash_shifts WHERE id=?',(shift_id,)).fetchone()
    if not shift or shift['status']!='ABERTO':raise Conflict('Caixa fechado ou inexistente. Atualize a tela.')
    original=c.execute('SELECT * FROM cash_movements WHERE id=?',(original_id,)).fetchone()
    if not original:raise ValueError('Movimento original não encontrado.')
    if c.execute('SELECT 1 FROM cash_reversals WHERE original_id=?',(original_id,)).fetchone():raise Conflict('Este movimento já foi estornado.')
    if original['method']=='Dinheiro':
        effect=original['amount'] if original['kind'] in ('RECEBIMENTO','REFORCO') else -original['amount']
        if shift_summary(c,shift)['expected_cash']-effect<0:raise ValueError('Dinheiro insuficiente no caixa para este estorno.')
    row=c.execute('INSERT INTO cash_reversals(shift_id,original_id,request_id,request_hash,created_at,user_id,reason) VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id',(shift_id,original_id,request,h,now,user['id'],reason)).fetchone()
    if not row:raise Conflict('Estorno já registrado. Atualize o caixa.')
    audit(c,user,'CAIXA_ESTORNO','caixa',shift_id,{'estorno_id':row['id'],'movimento_original':original_id,'motivo':reason})
    return {'id':row['id']},True

def close_shift(c,user,d,now,audit):
    request=key(d);shift_id=d.get('shift_id');counted=amount(d.get('counted_cash'),True);reason=short(d.get('reason',''),'Justificativa',False,300)
    if isinstance(shift_id,bool) or not isinstance(shift_id,int):raise ValueError('Caixa inválido.')
    h=digest({'shift_id':shift_id,'counted_cash':counted,'reason':reason})
    old=c.execute('SELECT * FROM cash_shifts WHERE close_request=?',(request,)).fetchone()
    if old:
        if old['close_hash']!=h:raise Conflict('Identificador já usado para outro fechamento.')
        return shift_summary(c,old),False
    row=c.execute('SELECT * FROM cash_shifts WHERE id=?',(shift_id,)).fetchone()
    if not row or row['status']!='ABERTO':raise Conflict('Caixa fechado ou inexistente. Atualize a tela.')
    expected=shift_summary(c,row)['expected_cash'];difference=counted-expected
    if difference and not reason:raise ValueError('Informe uma justificativa para a diferença de caixa.')
    updated=c.execute("UPDATE cash_shifts SET status='FECHADO',closed_at=?,closed_by=?,expected_cash=?,counted_cash=?,difference=?,close_reason=?,close_request=?,close_hash=? WHERE id=? AND status='ABERTO' RETURNING id",(now,user['id'],expected,counted,difference,reason,request,h,shift_id)).fetchone()
    if not updated:raise Conflict('Este caixa já foi fechado. Atualize a tela.')
    audit(c,user,'CAIXA_FECHADO','caixa',shift_id,{'esperado_centavos':expected,'contado_centavos':counted,'diferenca_centavos':difference})
    return shift_summary(c,c.execute('SELECT * FROM cash_shifts WHERE id=?',(shift_id,)).fetchone()),True
