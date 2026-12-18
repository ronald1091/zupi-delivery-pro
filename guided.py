"""Núcleo de conversa estruturada. Não recebe webhooks nem envia mensagens.

O adaptador futuro deve persistir o estado por conversa, validar e deduplicar
cada evento do provedor e gravar o pedido confirmado com transação atômica.
"""
import copy
import hashlib
import json

NEXT = '__next__'
YES = '__yes__'
NO = '__no__'
CONFIRM = '__confirm__'
CANCEL = '__cancel__'


def start(phone, delivery_fee):
    if not isinstance(phone, str) or not phone.strip() or len(phone)>40:
        raise ValueError('Telefone da conversa inválido.')
    if isinstance(delivery_fee, bool) or not isinstance(delivery_fee, int) or not 0 <= delivery_fee <= 100000000:
        raise ValueError('Configure a taxa de entrega em centavos antes de iniciar.')
    return {'stage':'name', 'phone':phone.strip(), 'delivery':delivery_fee, 'items':[], 'draft':None}


def quote(session, settings, validate_order):
    raw = {'customer':session['customer'], 'phone':session['phone'], 'address':session['address'],
           'payment':session['payment'], 'notes':'', 'delivery':session['delivery'], 'discount':0,
           'items':copy.deepcopy(session['items'])}
    order = validate_order(raw, settings)
    # O resumo serve para detectar mudanças de preço/opções antes da confirmação.
    signature = hashlib.sha256(json.dumps(order,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return raw, order, signature


def step(session, answer, settings, sizes, complements, extras, validate_order):
    """Avança uma etapa e devolve (novo_estado, resultado).

    Os IDs de opções são strings, para serem adaptados pelo conector oficial.
    Em 'confirmed', raw_order deve ser gravado exatamente uma vez pelo chamador.
    """
    s=copy.deepcopy(session)
    if not isinstance(answer,str): raise ValueError('Escolha inválida.')
    answer=answer.strip()
    stage=s.get('stage')
    result={'stage':stage,'choices':[]}
    if stage in ('confirmed','cancelled'):
        raise ValueError('Conversa encerrada.')
    if answer==CANCEL:
        s['stage']='cancelled'; return s,{'stage':'cancelled','message':'Pedido cancelado antes de ser registrado.'}
    if stage=='name':
        if not 1<=len(answer)<=100: raise ValueError('Informe seu nome (até 100 caracteres).')
        s['customer']=answer; s['stage']='address'
        result={'stage':'address','message':'Informe o endereço completo para entrega.'}
    elif stage=='address':
        if not 1<=len(answer)<=300: raise ValueError('Informe o endereço completo (até 300 caracteres).')
        s['address']=answer; s['stage']='size'
        result={'stage':'size','message':'Escolha o tamanho do açaí.','choices':list(sizes)}
    elif stage=='size':
        if answer not in sizes: raise ValueError('Escolha um tamanho do cardápio.')
        if settings['prices'].get(answer) is None: raise ValueError('Este tamanho está sem preço configurado.')
        s['draft']={'size':answer,'qty':1,'complements':[],'extras':[],'notes':''}
        s['stage']='complements'
        result={'stage':'complements','message':'Selecione ou retire complementos; depois escolha Avançar.', 'choices':list(complements)+[NEXT], 'selected':[],'limit':settings['free_limits'][answer]}
    elif stage=='complements':
        if answer==NEXT:
            s['stage']='extras'; result={'stage':'extras','message':'Selecione ou retire adicionais pagos; depois escolha Avançar.','choices':list(extras)+[NEXT], 'selected':[]}
        else:
            if answer not in complements: raise ValueError('Complemento inválido.')
            selected=s['draft']['complements']
            if answer in selected: selected.remove(answer)
            else:
                if len(selected)>=settings['free_limits'][s['draft']['size']]: raise ValueError('Limite de complementos gratuitos atingido.')
                selected.append(answer)
            result={'stage':'complements','message':'Selecione ou retire complementos; depois escolha Avançar.','choices':list(complements)+[NEXT], 'selected':selected,'limit':settings['free_limits'][s['draft']['size']]}
    elif stage=='extras':
        if answer==NEXT:
            s['items'].append(s['draft']); s['draft']=None; s['stage']='more'
            result={'stage':'more','message':'Deseja adicionar outro item?','choices':[YES,NO]}
        else:
            if answer not in extras: raise ValueError('Adicional inválido.')
            if settings['extra_prices'].get(answer) is None: raise ValueError('Este adicional está sem preço configurado.')
            selected=s['draft']['extras']
            if answer in selected: selected.remove(answer)
            else: selected.append(answer)
            result={'stage':'extras','message':'Selecione ou retire adicionais pagos; depois escolha Avançar.','choices':list(extras)+[NEXT], 'selected':selected}
    elif stage=='more':
        if answer==YES:
            if len(s['items'])>=50: raise ValueError('Limite de itens atingido.')
            s['stage']='size'; result={'stage':'size','message':'Escolha o tamanho do próximo item.','choices':list(sizes)}
        elif answer==NO:
            s['stage']='payment'; result={'stage':'payment','message':'Escolha a forma de pagamento.','choices':['PIX','Dinheiro','Cartão de débito','Cartão de crédito']}
        else: raise ValueError('Escolha sim ou não.')
    elif stage=='payment':
        if answer not in ('PIX','Dinheiro','Cartão de débito','Cartão de crédito'): raise ValueError('Forma de pagamento inválida.')
        s['payment']=answer
        raw, order, signature=quote(s,settings,validate_order)
        s['quote_hash']=signature; s['stage']='confirm'
        result={'stage':'confirm','message':'Confira o pedido e confirme ou cancele.','quote':order,'choices':[CONFIRM,CANCEL]}
    elif stage=='confirm':
        if answer!=CONFIRM: raise ValueError('Confirme ou cancele o pedido.')
        raw, order, signature=quote(s,settings,validate_order)
        if signature!=s.get('quote_hash'):
            s['quote_hash']=signature
            result={'stage':'confirm','message':'O preço ou o pedido mudou. Confira e confirme novamente.','quote':order,'choices':[CONFIRM,CANCEL]}
        else:
            s['stage']='confirmed'
            result={'stage':'confirmed','message':'Confirmação recebida; aguardando registro pelo integrador.','raw_order':raw,'quote':order}
    else: raise ValueError('Etapa de conversa inválida.')
    return s,result
