import os, tempfile, re
from pathlib import Path
# тесты выполняются изолированно, рабочие данные не затрагиваются
root=tempfile.TemporaryDirectory(prefix='dc_monitor_test_')
os.environ['DC_RUNTIME']=root.name
os.environ['DATABASE_URL']=f'sqlite:///{root.name}/test.db'
os.environ.pop('REDIS_URL',None)
from fastapi.testclient import TestClient
from app.main import app
from app.db import Session, Asset, Reading, settings
from app.services import metrics, backup_list, restore_payload
import pytest

@pytest.fixture(scope='module')
def client():
    with TestClient(app) as c: yield c

def token(c):
    r=c.get('/login' if not c.cookies else '/')
    m=re.search(r'name="token" value="([^"]+)"',r.text)
    if not m: m=re.search(r'name="token" value="([^"]+)"',c.get('/login').text)
    return m.group(1)

def login(c,name='admin',password='Admin2026!'):
    c.cookies.clear(); t=token(c)
    return c.post('/login',data=dict(username=name,password=password,token=t),follow_redirects=False)

def post(c,path,**data): return c.post(path,data=dict(token=token(c),**data),follow_redirects=False)

def test_unauthorized(client):
    client.cookies.clear(); assert client.get('/',follow_redirects=False).status_code==303
    assert client.get('/api/metrics').status_code==401

def test_login_and_pages(client):
    assert login(client).status_code==303
    for path in ['/','/telemetry','/assets','/ecology','/settings','/backups','/users','/audit','/about','/report.csv']:
        assert client.get(path).status_code==200,path
    assert client.get('/api/metrics').json()['readings']>2000

def test_energy_formula(client):
    with Session() as db:
        m=metrics(db); assert m['pue']==pytest.approx(m['total']/m['it'],abs=.001)
        assert m['total']==pytest.approx(m['it']+m['cooling']+m['other'],abs=.03)
        assert m['cost']==pytest.approx(m['total']*float(settings(db)['tariff']),abs=.10)
        assert 0<=m['index']<=100
        assert m['duplicate_bytes']>0 and m['dark_bytes']>0
        assert m['candidate_bytes']<=m['volume']

def test_roles_and_csrf(client):
    assert login(client,'auditor','Auditor2026!').status_code==303
    assert client.get('/backups').status_code==403
    assert post(client,'/assets/scan').status_code==403
    assert login(client).status_code==303
    assert client.post('/assets/scan',data={'token':'wrong'}).status_code==403

def test_crud_and_search(client):
    data=dict(id=0,name='test-object',category='logs',owner='test',size=123456,checksum='a'*64,family='test',accessed='2025-01-01T10:00')
    assert post(client,'/assets/save',**data).status_code==303
    with Session() as db: aid=db.query(Asset).filter_by(name='test-object').one().id
    data.update(id=aid,size=999999)
    assert post(client,'/assets/save',**data).status_code==303
    assert 'test-object' in client.get('/assets?q=test-object').text
    assert post(client,f'/assets/{aid}/action',action='archive').status_code==303
    assert post(client,f'/assets/{aid}/action',action='delete',confirm='DELETE').status_code==400 # retention not expired
    with Session() as db:
        db.get(Asset,aid).modified='2020-01-01 00:00:00'; db.commit()
    assert post(client,f'/assets/{aid}/action',action='delete',confirm='DELETE').status_code==303
    with Session() as db: assert db.get(Asset,aid).status=='deleted'

def test_csv_validation_and_import(client):
    with Session() as db: n=db.query(Reading).count()
    head='ts,zone,it,cooling,other,load,duration\n'
    row='2025-01-01 00:00:00,Test,10,5,1,50,1\n'
    r=client.post('/telemetry/import',data={'token':token(client)},files={'file':('test.csv',head+row,'text/csv')},follow_redirects=False); assert r.status_code==303
    r=client.post('/telemetry/import',data={'token':token(client)},files={'file':('test.csv',head+row,'text/csv')},follow_redirects=False); assert r.status_code==303
    bad='2025-01-01 01:00:00,Test,-10,5,1,50,1\n'
    r=client.post('/telemetry/import',data={'token':token(client)},files={'file':('test.csv',head+bad,'text/csv')},follow_redirects=False); assert r.status_code==400
    with Session() as db: assert db.query(Reading).count()==n+1

def test_backup_chain_and_restore(client):
    assert post(client,'/backups/create',kind='full').status_code==303
    with Session() as db: before=db.query(Asset).count()
    data=dict(id=0,name='backup-check',category='logs',owner='test',size=10,checksum='b'*64,family='test2',accessed='2025-01-01T10:00')
    assert post(client,'/assets/save',**data).status_code==303
    assert post(client,'/backups/create',kind='incremental').status_code==303
    inc,full=backup_list()[:2]; assert inc['parent']==full['name']
    assert len(restore_payload(inc['name'])['assets'])==before+1
    assert post(client,f"/backups/{inc['name']}/action",action='verify').status_code==303
    assert post(client,f"/backups/{full['name']}/action",action='restore',confirm='RESTORE').status_code==303
    with Session() as db: assert db.query(Asset).count()==before
    assert login(client).status_code==303
    assert post(client,f"/backups/{inc['name']}/action",action='restore',confirm='RESTORE').status_code==303
    with Session() as db: assert db.query(Asset).count()==before+1
