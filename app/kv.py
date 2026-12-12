"""Нереляционное хранилище снимков метрик: Redis либо локальная БД dbm."""
import dbm, json, os, threading
from .db import ROOT
lock = threading.Lock()

def client():
    url = os.getenv('REDIS_URL')
    if url:
        import redis
        return redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    return None

def put(key, value):
    payload = json.dumps(value, ensure_ascii=False)
    r = client()
    if r is not None:
        r.set('dc:'+key, payload)
    else:
        with lock, dbm.open(str(ROOT/'metrics'), 'c') as store:
            store[key] = payload.encode()

def all_snapshots():
    r = client()
    if r is not None:
        return [json.loads(v) for k in sorted(r.scan_iter('dc:snapshot:*')) if (v := r.get(k))]
    with lock, dbm.open(str(ROOT/'metrics'), 'c') as store:
        return [json.loads(store[k]) for k in sorted(store.keys()) if k.startswith(b'snapshot:')]

def mode():
    return 'Redis' if os.getenv('REDIS_URL') else 'dbm (локальное key-value)'
