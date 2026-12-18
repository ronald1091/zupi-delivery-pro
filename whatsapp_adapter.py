"""Adaptador de formato WhatsApp Cloud API; não executa chamadas de rede.

As funções não implementam webhook HTTP, sessão, consentimento, deduplicação,
transação, fila, persistência, armazenamento de credenciais ou envio. Elas só
podem ser usadas por um serviço autorizado que implemente esses requisitos.
"""
import hashlib
import hmac
import json
import re

MAX_WEBHOOK_BYTES = 3 * 1024 * 1024
LABELS = {'__next__':'Avançar', '__yes__':'Sim, adicionar', '__no__':'Não, continuar',
          '__confirm__':'Confirmar pedido', '__cancel__':'Cancelar pedido'}


def parse_signed_webhook(raw, signature, app_secret):
    """Valida HMAC sobre bytes originais e extrai mensagens individuais.

    Requer o segredo em memória provido pelo chamador; não o armazena. A
    verificação da assinatura não substitui a verificação do ID da conta/loja,
    nem impede reenvio de um evento autêntico. O integrador deve fazer ambas.
    """
    if not isinstance(raw,bytes) or len(raw)>MAX_WEBHOOK_BYTES:
        raise ValueError('Corpo de webhook inválido ou muito grande.')
    if not isinstance(app_secret,bytes) or not app_secret:
        raise ValueError('Verificador de assinatura indisponível.')
    if not isinstance(signature,str) or not re.fullmatch(r'sha256=[0-9a-fA-F]{64}',signature):
        raise ValueError('Assinatura ausente ou inválida.')
    expected='sha256='+hmac.new(app_secret,raw,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,signature.lower()):
        raise ValueError('Assinatura inválida.')
    try: payload=json.loads(raw.decode('utf-8'))
    except (ValueError,UnicodeDecodeError) as e: raise ValueError('JSON de webhook inválido.') from e
    if not isinstance(payload,dict) or payload.get('object')!='whatsapp_business_account':
        raise ValueError('Objeto de webhook não reconhecido.')
    events=[]
    try:
        for entry in payload.get('entry',[]):
            business_id=entry['id']
            for change in entry.get('changes',[]):
                if change.get('field')!='messages': continue
                value=change['value']; phone_id=value['metadata']['phone_number_id']
                for message in value.get('messages',[]):
                    sender=message.get('from_user_id') or message.get('from')
                    if not all(isinstance(v,str) and v for v in (business_id,phone_id,sender,message.get('id'))):
                        raise ValueError('Identificadores de mensagem ausentes.')
                    ts=message.get('timestamp')
                    if not isinstance(ts,str) or not ts.isascii() or not ts.isdigit(): raise ValueError('Horário de mensagem inválido.')
                    kind=message.get('type')
                    event={'event_id':message['id'],'business_id':business_id,'business_phone_id':phone_id,
                           'sender_id':sender,'sender_kind':'bsuid' if message.get('from_user_id') else 'phone',
                           'timestamp':int(ts),'kind':kind}
                    if kind=='text':
                        answer=message['text']['body']
                        if not isinstance(answer,str): raise ValueError('Mensagem de texto inválida.')
                        event['answer']=answer
                    elif kind=='interactive' and message.get('interactive',{}).get('type')=='list_reply':
                        answer=message['interactive']['list_reply']['id']
                        if not isinstance(answer,str) or not answer: raise ValueError('Opção interativa inválida.')
                        event['kind']='list_reply'; event['answer']=answer
                    else: event['kind']='unsupported'
                    events.append(event)
    except (TypeError,KeyError,AttributeError) as e: raise ValueError('Estrutura do webhook inválida.') from e
    return events


def _brl(cents):
    if isinstance(cents,bool) or not isinstance(cents,int) or cents<0: raise ValueError('Valor monetário inválido.')
    return 'R$ '+str(cents//100)+','+str(cents%100).zfill(2)


def _quote_text(quote):
    lines=['Resumo do pedido:']
    for item in quote['items']:
        lines.append(str(item['qty'])+' x Açaí '+item['size']+' — '+_brl(item['unit_price']*item['qty']))
        if item['complements']: lines.append('Complementos: '+', '.join(item['complements']))
        if item['extras']: lines.append('Adicionais: '+', '.join(x['name'] for x in item['extras']))
    lines.extend(['Entrega: '+_brl(quote['delivery']), 'Desconto: '+_brl(quote['discount']),
                  'Total: '+_brl(quote['total']), 'Pagamento: '+quote['payment'],
                  'Cliente: '+quote['customer'], 'Endereço: '+quote['address']])
    return '\n'.join(lines)


def build_service_message(recipient, result):
    """Monta o JSON da Cloud API; não envia e não comprova autorização.

    Só usar com consentimento válido e janela de atendimento aberta. O
    chamador é responsável por verificar isso e registrar a entrega. Fora da
    janela é necessário outro fluxo de templates aprovados.
    """
    if not isinstance(recipient,dict) or recipient.get('kind') not in ('phone','bsuid'):
        raise ValueError('Destinatário inválido.')
    rid=recipient.get('id')
    if not isinstance(rid,str): raise ValueError('Destinatário inválido.')
    if recipient['kind']=='phone':
        if not re.fullmatch(r'\+?[1-9][0-9]{9,14}',rid): raise ValueError('Telefone internacional inválido.')
        target={'to':'+'+rid.lstrip('+')}
    else:
        if not re.fullmatch(r'US\.[A-Za-z0-9.]{1,100}',rid): raise ValueError('BSUID inválido.')
        target={'recipient':rid}
    if not isinstance(result,dict) or not isinstance(result.get('message'),str) or not result['message'].strip():
        raise ValueError('Mensagem inválida.')
    if result.get('stage')=='confirmed' and not result.get('order_id'):
        raise ValueError('Confirmação não pode ser enviada antes do registro do pedido.')
    body=result['message'].strip()
    if result.get('selected'):
        body+='\nSelecionados: '+', '.join(result['selected'])
    if result.get('limit') is not None: body+='\nLimite gratuito: '+str(result['limit'])
    if result.get('quote'): body+='\n\n'+_quote_text(result['quote'])
    if len(body)>4096: raise ValueError('Resumo longo demais; apresente em mensagens separadas antes de confirmar.')
    base={'messaging_product':'whatsapp','recipient_type':'individual',**target}
    choices=result.get('choices',[])
    if choices:
        if not isinstance(choices,list) or len(choices)>10 or len(set(choices))!=len(choices): raise ValueError('Lista de opções inválida.')
        rows=[]
        for choice in choices:
            if not isinstance(choice,str) or not 1<=len(choice)<=200: raise ValueError('ID de opção inválido.')
            label=LABELS.get(choice,choice)
            if len(label)>24: raise ValueError('Título da opção excede o limite do WhatsApp.')
            rows.append({'id':choice,'title':label})
        base.update({'type':'interactive','interactive':{'type':'list','body':{'text':body},'action':{'button':'Escolher','sections':[{'title':'Opções','rows':rows}]}}})
    else:
        base.update({'type':'text','text':{'body':body}})
    return base
