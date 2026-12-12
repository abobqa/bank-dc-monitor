import csv, random, math, os, hashlib
from datetime import datetime, timedelta, timezone
from .db import *
from .security import hash_password

ZONES = {'Зал A — банковские сервисы':(74, 0.39), 'Зал B — аналитика и DWH':(55, 0.42), 'Зал C — резервный контур':(30, 0.48)}

def generate_source():
    rng = random.Random(42)
    end = datetime.now(timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    path = SOURCE/'telemetry.csv'
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['ts','zone','it','cooling','other','load','duration'])
        for i in range(30*24):
            t = end - timedelta(hours=30*24-i)
            for z,(base,ratio) in ZONES.items():
                office = 1 if 8 <= t.hour < 20 else .60
                if t.weekday() >= 5: office *= .84
                load = min(95, max(8, 70*office + rng.uniform(-12,12) + (10 if z.startswith('Зал A') else -8)))
                it = base*(.48+.85*load/100)+rng.uniform(-1.5,1.5)
                cooling = it*(ratio + .06*math.sin(t.hour/24*2*math.pi)) + rng.uniform(0,2)
                other = it*.10+2
                if i%127==0: cooling *= 1.35
                writer.writerow([t.isoformat(sep=' '),z,round(it,3),round(cooling,3),round(other,3),round(load,2),1])
    for cat in CATEGORIES:
        (SOURCE/cat).mkdir(exist_ok=True)
    for cat,n in [('logs',5),('reports',4),('backups',4),('datasets',5)]:
        for j in range(n):
            p = SOURCE/cat/f'{cat}_{j//2}_v{j%2+1}.dat'
            payload = (f'Синтетический объект {cat} {j//2}\n'.encode() * (10000+j//2*1500))
            if j%2 and j!=1: payload += b'new version\n'
            p.write_bytes(payload)
            mtime = (end-timedelta(days=15+j*35)).replace(tzinfo=timezone.utc).timestamp()
            atime = (end-timedelta(days=5+j*35)).replace(tzinfo=timezone.utc).timestamp()
            os.utime(p,(atime,mtime))
    return path

def initialize():
    Base.metadata.create_all(engine)
    with Session() as db:
        if db.query(Setting).filter_by(key='initialized').first(): return
        for key,value in DEFAULTS.items(): db.add(Setting(key=key,value=value))
        for name,role,pw in [('admin','admin','Admin2026!'),('engineer','engineer','Engineer2026!'),('auditor','auditor','Auditor2026!')]:
            db.add(User(username=name,role=role,password=hash_password(pw)))
        path = generate_source()
        from .services import import_readings, inventory, retention
        import_readings(db,path)
        inventory(db)
        retention(db,'system')
        db.add(Setting(key='initialized',value='1'))
        log(db,'system','Инициализация','Созданы синтетические данные за 30 суток и учебные учётные записи')
        db.commit()
