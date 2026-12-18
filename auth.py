"""Autenticação com sessões e limites persistidos no banco da aplicação."""
import hashlib
import hmac
import os
import re
import secrets
import time

ROLES=('Administrador','Atendente','Produção','Entregador')
# Legado para compatibilidade de testes antigos; não participa da autenticação.
SESSIONS={}
FAILED={}
SESSION_SECONDS=8*3600
LOGIN_WINDOW=300
GLOBAL_LOGIN_LIMIT=60
USER_LOGIN_LIMIT=10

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

def token_hash(token):
    if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token): return None
    return hashlib.sha256(token.encode('ascii')).hexdigest()

def new_session(c,user_id):
    current=time.time()
    c.execute('DELETE FROM auth_sessions WHERE expires_at<=?',(current,))
    token=secrets.token_urlsafe(32)
    c.execute('INSERT INTO auth_sessions(token_hash,user_id,expires_at) VALUES(?,?,?)',
              (token_hash(token),user_id,current+SESSION_SECONDS))
    return token

def session_user_id(c,token):
    digest=token_hash(token)
    if not digest:return None
    row=c.execute('SELECT user_id FROM auth_sessions WHERE token_hash=? AND expires_at>?',
                  (digest,time.time())).fetchone()
    return row['user_id'] if row else None

def revoke_user_sessions(c,user_id):
    c.execute('DELETE FROM auth_sessions WHERE user_id=?',(user_id,))

def sign_out(c,token):
    digest=token_hash(token)
    if digest:c.execute('DELETE FROM auth_sessions WHERE token_hash=?',(digest,))

def allow_login(c,user_id):
    """Contabiliza TODAS as tentativas, sob o lock transacional do chamador.

    Limites globais e por usuário existente, sem guardar nomes ou endereços IP.
    Contadores de janela fixa não são zerados após sucesso.
    """
    current=time.time()
    c.execute('DELETE FROM auth_login_limits WHERE window_start<=?',(current-LOGIN_WINDOW,))
    global_row=c.execute('SELECT attempts FROM auth_login_limits WHERE scope=?',('global',)).fetchone()
    if global_row and global_row['attempts']>=GLOBAL_LOGIN_LIMIT:return False
    c.execute('INSERT INTO auth_login_limits(scope,window_start,attempts) VALUES(?,?,1) '
              'ON CONFLICT(scope) DO UPDATE SET attempts=auth_login_limits.attempts+1',('global',current))
    if user_id is None:return True
    scope='user:'+str(user_id)
    row=c.execute('SELECT attempts FROM auth_login_limits WHERE scope=?',(scope,)).fetchone()
    if row and row['attempts']>=USER_LOGIN_LIMIT:return False
    c.execute('INSERT INTO auth_login_limits(scope,window_start,attempts) VALUES(?,?,1) '
              'ON CONFLICT(scope) DO UPDATE SET attempts=auth_login_limits.attempts+1',(scope,current))
    return True
