"""Инвентаризация, измерения и операции жизненного цикла."""
import csv, hashlib, math, re, json, zlib, io, os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .db import *
from .security import CIPHER
from . import kv


def import_readings(db, source):
    existing = {(r.ts,r.zone) for r in db.query(Reading).all()}
    inserted = skipped = 0
    with Path(source).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not {'ts','zone','it','cooling','other','load','duration'} <= set(reader.fieldnames or []):
            raise ValueError('Неверные столбцы CSV. Используйте шаблон телеметрии.')
        for n,r in enumerate(reader,2):
            try:
                dt = datetime.fromisoformat(r['ts'])
                if dt.tzinfo: dt=dt.astimezone(timezone.utc).replace(tzinfo=None)
                ts = dt.isoformat(sep=' ',timespec='seconds')
                zone=r['zone'].strip()
                values={k:float(r[k]) for k in ('it','cooling','other','load','duration')}
                if not zone or len(zone)>50 or any(not math.isfinite(v) or v<0 for v in values.values()) or values['it']<=0 or not 0<values['duration']<=24 or values['load']>100:
                    raise ValueError()
            except (TypeError, ValueError, KeyError) as e:
                raise ValueError(f'Некорректная телеметрия в строке {n}.') from e
            if (ts,zone) in existing: skipped+=1; continue
            db.add(Reading(ts=ts,zone=zone,**values)); existing.add((ts,zone)); inserted+=1
    db.flush()
    return inserted,skipped


def inventory(db):
    count=0
    for p in sorted(SOURCE.rglob('*')):
        if not p.is_file() or p.is_symlink() or p.name=='telemetry.csv' or not p.resolve().is_relative_to(SOURCE.resolve()): continue
        name=p.relative_to(SOURCE).as_posix()
        if len(name)>200: continue
        st=p.stat()
        def stamp(v): return datetime.fromtimestamp(v,timezone.utc).replace(tzinfo=None,microsecond=0).isoformat(sep=' ')
        with p.open('rb') as f: checksum=hashlib.file_digest(f,'sha256').hexdigest()
        # чтение для расчёта хеша не считается пользовательским обращением
        os.utime(p,ns=(st.st_atime_ns,st.st_mtime_ns))
        row=db.query(Asset).filter_by(name=name).first()
        if row and row.status=='deleted': continue
        category=name.split('/')[0] if name.split('/')[0] in CATEGORIES else 'datasets'
        values=dict(category=category,size=st.st_size,owner='ИТ-служба',created=stamp(getattr(st,'st_birthtime',st.st_mtime)),modified=stamp(st.st_mtime),accessed=stamp(st.st_atime),checksum=checksum,family=re.sub(r'_v\d+(?=\.[^.]+$)','',name),origin='file')
        if row:
            for k,v in values.items(): setattr(row,k,v)
        else: db.add(Asset(name=name,status='active',**values))
        count+=1
    db.flush(); return count


def age(value):
    return max(0,(datetime.now(timezone.utc).replace(tzinfo=None)-datetime.fromisoformat(value)).days)


def retention(db,actor):
    s=settings(db); count=0
    for a in db.query(Asset).filter_by(status='active').all():
        if age(a.modified)>=int(s['retention_'+a.category]):
            a.status='archived'; log(db,actor,'Автоархивирование',a.name); count+=1
    return count


def metrics(db,days=30,zone=''):
    s=settings(db); cutoff=(datetime.now(timezone.utc).replace(tzinfo=None,minute=0,second=0,microsecond=0)-timedelta(days=days)).isoformat(sep=' ')
    q=db.query(Reading).filter(Reading.ts>=cutoff)
    if zone: q=q.filter_by(zone=zone)
    readings=q.order_by(Reading.ts).all()
    totals=defaultdict(float); daily=defaultdict(lambda:defaultdict(float)); zones=defaultdict(lambda:defaultdict(float)); hours=defaultdict(float)
    alerts=[]
    for r in readings:
        total=r.it+r.cooling+r.other
        for key,value in [('it',r.it*r.duration),('cooling',r.cooling*r.duration),('other',r.other*r.duration),('total',total*r.duration)]:
            totals[key]+=value; daily[r.ts[:10]][key]+=value; zones[r.zone][key]+=value
        hours[r.ts]+=total
        if total/r.it>float(s['pue_target']): alerts.append({'ts':r.ts,'zone':r.zone,'pue':round(total/r.it,3),'kw':round(total,2)})
    pue=totals['total']/totals['it'] if totals['it'] else None
    a=db.query(Asset).filter(Asset.status!='deleted').all()
    volume=sum(x.size for x in a); bycat=defaultdict(int); duplicates=[]; versions=[]; dark=[]; groups=defaultdict(list); families=defaultdict(list)
    for x in a:
        bycat[x.category]+=x.size; groups[x.checksum].append(x); families[x.family].append(x)
        if age(x.accessed)>=int(s['dark_days']): dark.append(x)
    for g in groups.values(): duplicates.extend(sorted(g,key=lambda x:(x.modified,x.id),reverse=True)[1:])
    for g in families.values(): versions.extend(sorted(g,key=lambda x:(x.modified,x.id),reverse=True)[1:])
    candidate={x.id:x for x in [*duplicates,*versions,*dark]}; saved=sum(x.size for x in candidate.values())
    frac=lambda n: n/volume if volume else 0
    dup=sum(x.size for x in duplicates); old=sum(x.size for x in dark)
    backup=sum(x.size for x in a if x.category=='backups'); expired=sum(x.size for x in a if age(x.modified)>=int(s['retention_'+x.category])); bad=sum(1 for x in a if not x.owner or not x.checksum or x.size<=0)
    ratio=lambda value: min(1,max(0,value))
    # учебный индекс: штрафы за инфраструктурные потери, избыточность и неактуальность
    index=100*(1-(.5*ratio(1-1/pue)+.25*frac(dup)+.15*frac(old)+.10*(bad/len(a) if a else 0))) if pue else None
    storage_gb=volume/1e9; saved_gb=saved/1e9; energy_saving=max(0,totals['total']-float(s['pue_target'])*totals['it'])
    labels={x.id:[] for x in candidate.values()}
    for label,group in [('Дубликат',duplicates),('Старая версия',versions),('Тёмные данные',dark)]:
        for x in group: labels[x.id].append(label)
    return dict(days=days,zone=zone,readings=len(readings),total=round(totals['total'],2),it=round(totals['it'],2),cooling=round(totals['cooling'],2),other=round(totals['other'],2),pue=round(pue,3) if pue else None,peak=round(max(hours.values(),default=0),2),peak_events=sum(v>float(s['peak_kw']) for v in hours.values()),cost=round(totals['total']*float(s['tariff']),2),co2=round(totals['total']*float(s['carbon']),2),index=round(index,2) if index is not None else None,energy_saving=round(energy_saving,2),saving_cost=round(energy_saving*float(s['tariff']),2),daily=[{'date':k,**{x:round(v,2) for x,v in t.items()},'pue':round(t['total']/t['it'],3)} for k,t in sorted(daily.items())],zones=[{'name':k,**{x:round(v,2) for x,v in t.items()},'pue':round(t['total']/t['it'],3)} for k,t in zones.items()],alerts=alerts[-100:][::-1],alert_count=len(alerts),assets=len(a),users=db.query(User).count(),volume=volume,category=dict(bycat),duplicate_bytes=dup,dark_bytes=old,backup_bytes=backup,expired_bytes=expired,bad=bad,duplicate_pct=round(100*frac(dup),2),dark_pct=round(100*frac(old),2),backup_pct=round(100*frac(backup),2),expired_pct=round(100*frac(expired),2),bad_pct=round(100*bad/len(a),2) if a else 0,mean_age=round(sum(age(x.modified) for x in a)/len(a),1) if a else 0,max_age=max((age(x.modified) for x in a),default=0),storage_energy=round(storage_gb*float(s['storage_kwh']),6),storage_cost=round(storage_gb*float(s['storage_cost']),6),candidate_bytes=saved,storage_saving=round(saved_gb*float(s['storage_kwh']),6),storage_cost_saving=round(saved_gb*float(s['storage_cost']),6),candidates=[{'id':x.id,'name':x.name,'size':x.size,'reason':', '.join(labels[x.id]),'status':x.status} for x in candidate.values()],settings=s)


def snapshot(db):
    m=metrics(db); data={k:m[k] for k in ('index','total','pue','volume','duplicate_pct','dark_pct')}; data['ts']=datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=' ',timespec='microseconds'); kv.put('snapshot:'+data['ts'],data); return data

MODELS=[Asset,Reading,Setting,User,Audit]

def digest(data): return hashlib.sha256(data).hexdigest()

def backup_list():
    return sorted([json.loads(p.read_text()) for p in BACKUPS.glob('*.json')], key=lambda x:x['ts'], reverse=True)

def restore_payload(name,seen=None):
    if not re.fullmatch(r'[0-9a-f]{24}',name): raise ValueError('Некорректное имя копии')
    seen=set() if seen is None else seen
    if name in seen: raise ValueError('Цикл в цепочке копий')
    seen.add(name)
    meta=json.loads((BACKUPS/(name+'.json')).read_text()); raw=(BACKUPS/(name+'.bin')).read_bytes()
    if digest(raw)!=meta['sha256']: raise ValueError('Контрольная сумма не совпадает')
    data=json.loads(zlib.decompress(CIPHER.decrypt(raw)))
    if meta['type']=='full': return data
    parent=restore_payload(meta['parent'],seen)
    for table,delta in data.items():
        key='key' if table=='settings' else 'id'; current={str(x[key]):x for x in parent[table]}
        for k in delta['removed']: current.pop(k,None)
        for r in delta['changed']: current[str(r[key])]=r
        parent[table]=list(current.values())
    return parent

def create_backup(db,kind):
    import secrets
    if kind not in ('full','incremental'): raise ValueError('Неизвестный тип копии')
    current={m.__tablename__:rows(db,m) for m in MODELS}; payload=current; parent=None
    if kind=='incremental':
        previous=backup_list()
        if not previous: raise ValueError('Сначала создайте полную копию')
        parent=previous[0]['name']; base=restore_payload(parent); payload={}
        for table,items in current.items():
            key='key' if table=='settings' else 'id'; old={str(x[key]):x for x in base[table]}; new={str(x[key]):x for x in items}
            payload[table]={'changed':[x for k,x in new.items() if old.get(k)!=x],'removed':list(old.keys()-new.keys())}
    name=secrets.token_hex(12); raw=CIPHER.encrypt(zlib.compress(json.dumps(payload,ensure_ascii=False).encode())); meta={'name':name,'ts':datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='microseconds'),'type':kind,'parent':parent,'sha256':digest(raw),'size':len(raw)}
    (BACKUPS/(name+'.bin')).write_bytes(raw); (BACKUPS/(name+'.json')).write_text(json.dumps(meta,ensure_ascii=False)); return meta

def restore_backup(db,name):
    data=restore_payload(name)
    for m in reversed(MODELS): db.query(m).delete()
    for m in MODELS: db.bulk_insert_mappings(m,data[m.__tablename__])
    db.flush()
    if db.bind.dialect.name=='postgresql':
        from sqlalchemy import text
        for m in MODELS:
            if m is Setting: continue
            t=m.__tablename__; db.execute(text(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {t}"))
    return sum(map(len,data.values()))
