"""Conector WhatsApp Cloud API para a prévia de testes do ZUPI.

Liga o cardápio guiado (guided.py) ao webhook oficial da Meta. Só funciona
quando as quatro variáveis WHATSAPP_* estão definidas no servidor. Os segredos
ficam apenas em variáveis de ambiente; nunca no banco, no código ou nos logs.

Garantias:
- Toda notificação precisa de assinatura HMAC válida (X-Hub-Signature-256).
- Só mensagens para o phone_number_id configurado são processadas.
- Com WHATSAPP_ALLOWED_SENDERS definido, só esses números são atendidos.
- Cada mensagem (wamid) é processada uma única vez, mesmo com reenvio da Meta.
- O pedido é gravado na mesma transação que avança a conversa.
- Respostas ficam numa caixa de saída e são enviadas depois do commit.
"""
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request

import guided
import whatsapp_adapter

GRAPH_URL = 'https://graph.facebook.com/v21.0/'
SESSION_TTL = 2 * 3600
MAX_SEND_ATTEMPTS = 5
START_WORDS = {'oi', 'ola', 'olá', 'menu', 'cardapio', 'cardápio', 'pedido', 'pedir', 'iniciar', 'comecar', 'começar', 'bom dia', 'boa tarde', 'boa noite'}
CANCEL_WORDS = {'cancelar', 'cancela', 'sair', 'parar'}
PAYMENTS = ['PIX', 'Dinheiro', 'Cartão de débito', 'Cartão de crédito']

SCHEMA = '''
CREATE TABLE IF NOT EXISTS wa_sessions (sender TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wa_events (event_id TEXT PRIMARY KEY, sender TEXT NOT NULL, received_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wa_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL, sent_at TEXT, attempts INTEGER NOT NULL, last_error TEXT);
'''


def _digits(value):
    return re.sub(r'\D', '', value or '')


def config(env=None):
    env = os.environ if env is None else env
    values = {k: (env.get(k) or '').strip() for k in
              ('WHATSAPP_APP_SECRET', 'WHATSAPP_VERIFY_TOKEN', 'WHATSAPP_ACCESS_TOKEN', 'WHATSAPP_PHONE_NUMBER_ID')}
    allowed = {_digits(x) for x in (env.get('WHATSAPP_ALLOWED_SENDERS') or '').split(',') if _digits(x)}
    return {'enabled': all(values.values()),
            'app_secret': values['WHATSAPP_APP_SECRET'].encode(),
            'verify_token': values['WHATSAPP_VERIFY_TOKEN'],
            'access_token': values['WHATSAPP_ACCESS_TOKEN'],
            'phone_number_id': values['WHATSAPP_PHONE_NUMBER_ID'],
            'allowed': allowed}


def status(cfg, public_origin):
    """Resumo sem segredos para a tela de Integrações."""
    return {'configured': cfg['enabled'],
            'webhook_url': (public_origin or '') + '/api/whatsapp/webhook',
            'restricted_to_test_numbers': bool(cfg['allowed']),
            'allowed_senders': len(cfg['allowed'])}


def verify_subscription(query, cfg):
    """Confirmação do webhook pela Meta (GET com hub.challenge)."""
    if not cfg['enabled']:
        return None
    mode = (query.get('hub.mode') or [''])[0]
    token = (query.get('hub.verify_token') or [''])[0]
    challenge = (query.get('hub.challenge') or [''])[0]
    if mode != 'subscribe' or not re.fullmatch(r'[0-9A-Za-z_\-]{1,200}', challenge):
        return None
    if not hmac.compare_digest(token.encode(), cfg['verify_token'].encode()):
        return None
    return challenge


def _labels(choices):
    return [whatsapp_adapter.LABELS.get(x, x) for x in choices]


def _match_choice(answer, choices):
    """Aceita o ID da lista, o número da opção ou o texto da opção."""
    if answer in choices:
        return answer
    text = answer.strip()
    if text.isdigit() and 1 <= int(text) <= len(choices):
        return choices[int(text) - 1]
    folded = text.casefold()
    for choice, label in zip(choices, _labels(choices)):
        if folded in (choice.casefold(), label.casefold()):
            return choice
    return answer


def build_messages(recipient_id, result):
    """Converte o resultado do cardápio guiado em mensagens da Cloud API."""
    recipient = {'kind': 'phone', 'id': recipient_id}
    choices = result.get('choices') or []
    try:
        return [whatsapp_adapter.build_service_message(recipient, result)]
    except ValueError:
        if not choices:
            raise
    # Mais de 10 opções ou títulos longos: envia lista numerada em texto.
    plain = dict(result, choices=[])
    body = whatsapp_adapter.build_service_message(recipient, plain)['text']['body']
    lines = [body, ''] + [str(i + 1) + '. ' + label for i, label in enumerate(_labels(choices))]
    lines.append('\nResponda com o número da opção.')
    text = '\n'.join(lines)
    if len(text) > 4096:
        raise ValueError('Mensagem longa demais para o WhatsApp.')
    return [{'messaging_product': 'whatsapp', 'recipient_type': 'individual',
             'to': '+' + recipient_id.lstrip('+'), 'type': 'text', 'text': {'body': text}}]


def _queue(c, recipient, result, now):
    for payload in build_messages(recipient, result):
        c.execute('INSERT INTO wa_outbox(recipient,payload,created_at,sent_at,attempts,last_error) VALUES(?,?,?,?,?,?)',
                  (recipient, json.dumps(payload, ensure_ascii=False), now, None, 0, None))


def handle_events(c, events, cfg, menu, record_order, now):
    """Processa eventos já autenticados. Deve rodar dentro de uma transação.

    menu: dict com business, open, delivery, sizes, complements, extras,
    prices (settings para guided), validate (função de validação do pedido).
    record_order(c, raw_order, request_key) -> id do pedido.
    Retorna o número de eventos novos processados.
    """
    processed = 0
    for ev in events:
        if ev['business_phone_id'] != cfg['phone_number_id']:
            continue
        if ev['sender_kind'] != 'phone':
            continue
        sender = _digits(ev['sender_id'])
        if not sender or (cfg['allowed'] and sender not in cfg['allowed']):
            continue
        fresh = c.execute('INSERT INTO wa_events(event_id,sender,received_at) VALUES(?,?,?) ON CONFLICT(event_id) DO NOTHING RETURNING event_id',
                          (ev['event_id'], sender, now)).fetchone()
        if not fresh:
            continue
        processed += 1
        _process(c, sender, ev, cfg, menu, record_order, now)
    return processed


def _process(c, sender, ev, cfg, menu, record_order, now):
    row = c.execute('SELECT state FROM wa_sessions WHERE sender=?', (sender,)).fetchone()
    state = json.loads(row['state']) if row else None
    epoch = ev.get('timestamp') or int(time.time())
    active = bool(state and state.get('stage') not in ('confirmed', 'cancelled')
                  and epoch - state.get('ts', 0) <= SESSION_TTL)

    if ev['kind'] not in ('text', 'list_reply'):
        _queue(c, sender, {'message': 'Envie uma mensagem de texto ou escolha uma opção da lista.'}, now)
        return
    answer = ev['answer'].strip()[:300]

    if not active:
        if not menu['open'] or menu['delivery'] is None or not menu['sizes']:
            _queue(c, sender, {'message': menu['business'] + ': estamos fechados no momento. Tente mais tarde.'}, now)
            return
        state = guided.start(sender, menu['delivery'])
        state.update({'ts': epoch, 'key': ev['event_id'], 'last': None})
        result = {'stage': 'name', 'message': 'Olá! Você está no ' + menu['business'] + ' (PRÉVIA DE TESTES: o pedido não será entregue).\nPara começar, qual é o seu nome?\n\nA qualquer momento, envie "cancelar" para desistir.'}
        _save(c, sender, state, result, now)
        _queue(c, sender, result, now)
        return

    last_choices = (state.get('last') or {}).get('choices') or []
    if answer.casefold() in CANCEL_WORDS:
        answer = guided.CANCEL
    elif last_choices:
        answer = _match_choice(answer, last_choices)
    state['ts'] = epoch
    try:
        new_state, result = guided.step(state, answer, menu['prices'], menu['sizes'], menu['complements'],
                                        menu['extras'], menu['validate'])
    except ValueError as exc:
        retry = dict(state.get('last') or {'message': ''})
        retry['message'] = str(exc) + ('\n\n' + retry['message'] if retry.get('message') else '')
        if retry.get('stage') != 'confirm':
            retry.pop('quote', None)
        _save(c, sender, state, state.get('last'), now)
        _queue(c, sender, retry, now)
        return
    if result['stage'] == 'confirmed':
        raw = result.pop('raw_order')
        order_id = record_order(c, raw, sender + ':' + state['key'])
        result['order_id'] = order_id
        result['message'] = 'Pedido nº ' + str(order_id) + ' recebido! Obrigado.\n(PRÉVIA DE TESTES: este pedido não será preparado nem entregue.)'
        result.pop('quote', None)
    new_state['ts'] = epoch
    new_state['key'] = state['key']
    _save(c, sender, new_state, result, now)
    _queue(c, sender, result, now)


def _save(c, sender, state, last, now):
    state = dict(state)
    keep = {k: v for k, v in (last or {}).items() if k in ('stage', 'message', 'choices', 'selected', 'limit', 'quote')}
    state['last'] = keep or None
    c.execute('INSERT INTO wa_sessions(sender,state,updated_at) VALUES(?,?,?) ON CONFLICT(sender) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at',
              (sender, json.dumps(state, ensure_ascii=False), now))


def _post(cfg, payload, opener=None):
    req = urllib.request.Request(GRAPH_URL + cfg['phone_number_id'] + '/messages',
                                 data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), method='POST',
                                 headers={'Authorization': 'Bearer ' + cfg['access_token'],
                                          'Content-Type': 'application/json'})
    return (opener or urllib.request.urlopen)(req, timeout=5)


def flush_outbox(connect, cfg, now, lock, opener=None, limit=8):
    """Envia mensagens pendentes. Chamar fora de transações longas."""
    if not cfg['enabled']:
        return 0
    with lock, connect() as c:
        rows = [dict(r) for r in c.execute('SELECT id,payload FROM wa_outbox WHERE sent_at IS NULL AND attempts<? ORDER BY id LIMIT ?',
                                           (MAX_SEND_ATTEMPTS, limit)).fetchall()]
    sent = 0
    for row in rows:
        error = None
        try:
            with _post(cfg, json.loads(row['payload']), opener) as resp:
                if not 200 <= resp.status < 300:
                    error = 'HTTP ' + str(resp.status)
        except urllib.error.HTTPError as exc:
            detail = ''
            try:
                detail = json.loads(exc.read().decode('utf-8', 'replace')).get('error', {}).get('message', '')
            except Exception:
                pass
            error = ('HTTP ' + str(exc.code) + ' ' + detail)[:300]
        except Exception as exc:
            error = type(exc).__name__
        if error and cfg['access_token'] in error:
            error = error.replace(cfg['access_token'], '***')
        with lock, connect() as c:
            if error:
                c.execute('UPDATE wa_outbox SET attempts=attempts+1, last_error=? WHERE id=?', (error, row['id']))
            else:
                c.execute('UPDATE wa_outbox SET attempts=attempts+1, sent_at=?, last_error=NULL WHERE id=?', (now, row['id']))
                sent += 1
    return sent
