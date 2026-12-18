"""Autenticação local para avaliação; sessões somente na memória do servidor."""
import hashlib
import hmac
import os
import re
import secrets
import time

ROLES=('Administrador','Atendente','Produção','Entregador')
SESSIONS={}
FAILED={}

def username(value):
    if not isinstance(value,str): raise ValueError('Usuário inválido.')
    result=value.strip().lower()
    if not re.fullmatch(r'[a-z0-9._-]{3,40}',result): raise ValueError('Usuário deve ter de 3 a 40 letras sem acento, números, ponto, hífen ou sublinhado.')
    return result

def password_hash(value):
    if not isinstance(value,str) or not 10<=len(value)<=128: raise ValueError('Use uma senha com 10 a 128 caracteres.')
    salt=os.urandom(16)
    hashed=hashlib.scrypt(value.encode(),salt=salt,n=16384,r=8,p=1,dklen=32)
    return salt.hex()+':'+hashed.hex()

def check_password(value,stored):
    try:
        if not isinstance(value,str) or len(value)>128: return False
        salt,expected=stored.split(':',1)
        actual=hashlib.scrypt(value.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32)
        return hmac.compare_digest(actual,bytes.fromhex(expected))
    except (ValueError,TypeError): return False

def new_session(user_id):
    token=secrets.token_urlsafe(32)
    SESSIONS[token]={'user_id':user_id,'expires':time.time()+8*3600}
    return token

def session_user_id(token):
    s=SESSIONS.get(token)
    if not s:return None
    if s['expires']<=time.time(): SESSIONS.pop(token,None);return None
    return s['user_id']

def revoke_user_sessions(user_id):
    for token,session in list(SESSIONS.items()):
        if session['user_id']==user_id: SESSIONS.pop(token,None)

def sign_out(token):
    SESSIONS.pop(token,None)
