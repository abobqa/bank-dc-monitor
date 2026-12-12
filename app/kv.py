"""Снимки метрик: Redis, при недоступности — локальная очередь dbm."""
import dbm, json, os, threading, logging
from .db import ROOT
lock=threading.Lock()
logger=logging.getLogger(__name__)

def client():
    url=os.getenv('REDIS_URL')
    if url:
        import redis
        return redis.Redis.from_url(url,decode_responses=True,socket_connect_timeout=1,socket_timeout=1)
    return None

def put(key,value):
    payload=json.dumps(value,ensure_ascii=False)
    r=client()
    if r is not None:
        try: r.set('dc:'+key,payload); return
        except Exception as exc: logger.warning('Redis unavailable: %s',type(exc).__name__)
    with lock,dbm.open(str(ROOT/'metrics'),'c') as store: store[key]=payload.encode()

def all_snapshots():
    with lock,dbm.open(str(ROOT/'metrics'),'c') as store: local={k.decode():json.loads(store[k]) for k in store.keys() if k.startswith(b'snapshot:')}
    r=client()
    if r is not None:
        try:
            for k,v in local.items(): r.set('dc:'+k,json.dumps(v,ensure_ascii=False))
            remote={k[3:]:json.loads(v) for k in r.scan_iter('dc:snapshot:*') if (v:=r.get(k))}
            local.update(remote)
        except Exception as exc: logger.warning('Redis unavailable: %s',type(exc).__name__)
    return [local[k] for k in sorted(local)]

def mode():
    r=client()
    if r is not None:
        try:
            if r.ping(): return 'Redis'
        except Exception: return 'Redis недоступен · локальное key-value'
    return 'dbm (локальное key-value)'
