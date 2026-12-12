"""Веб-приложение мониторинга ЦОД."""
import csv, io, secrets, re, math, tempfile, hashlib
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form, Depends
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.exceptions import RequestValidationError
from cryptography.fernet import InvalidToken
from sqlalchemy import or_, asc, desc
from sqlalchemy.exc import SQLAlchemyError
from .db import *
from .security import SESSION_KEY, hash_password, verify_password
from .seed import initialize
from .services import *
from . import kv

@asynccontextmanager
async def lifespan(app):
    initialize()
    with Session() as db:
        retention(db,'system'); db.commit(); snapshot(db)
    yield

app=FastAPI(title='Мониторинг ЦОД банка', lifespan=lifespan)
app.add_middleware(SessionMiddleware,secret_key=SESSION_KEY,same_site='lax',max_age=3600)
BASE=Path(__file__).parent
app.mount('/static',StaticFiles(directory=BASE/'static'),name='static')
templates=Jinja2Templates(directory=BASE/'templates')
templates.env.filters['number']=lambda v: '—' if v is None else f'{v:,.2f}'.replace(',',' ').replace('.',',')
templates.env.filters['bytes']=lambda v: f'{v/1e6:,.2f} МБ'.replace(',',' ').replace('.',',')

def get_db():
    with Session() as db:
        try: yield db
        except Exception: db.rollback(); raise

def current(request,db):
    uid=request.session.get('uid'); return db.get(User,uid) if uid else None

def require(request,db,roles=None):
    user=current(request,db)
    if not user: raise HTTPException(401,'Войдите в систему')
    if roles and user.role not in roles: raise HTTPException(403,'Недостаточно прав для этой операции')
    return user

def csrf(request,token):
    expected=request.session.get('csrf','')
    if not expected or not secrets.compare_digest(expected,token): raise HTTPException(403,'Сессия формы устарела. Обновите страницу.')

def render(request,db,template,**kwargs):
    request.session.setdefault('csrf',secrets.token_urlsafe(24))
    return templates.TemplateResponse(request=request,name=template,context=dict(user=current(request,db),csrf=request.session['csrf'],message=request.session.pop('message',None),roles=ROLES,categories=CATEGORIES,**kwargs))

def redirect(request,url,message=None):
    if message: request.session['message']=message
    return RedirectResponse(url,303)

def finish(db,request,user,action,details,url,update=True):
    log(db,user.username,action,details); db.commit()
    if update: snapshot(db)
    return redirect(request,url,'Операция выполнена успешно.')

@app.exception_handler(StarletteHTTPException)
async def http_error(request,exc):
    if request.url.path.startswith('/api/'): return JSONResponse({'detail':exc.detail},status_code=exc.status_code)
    if exc.status_code==401: return RedirectResponse('/login',303)
    with Session() as db:
        response=render(request,db,'error.html',error=exc.detail,code=exc.status_code)
        response.status_code=exc.status_code; return response

@app.exception_handler(ValueError)
async def value_error(request,exc):
    return await http_error(request,HTTPException(400,str(exc)))

@app.exception_handler(RequestValidationError)
async def validation_error(request,exc):
    return await http_error(request,HTTPException(422,'Проверьте обязательные поля и формат введённых данных.'))

@app.exception_handler(InvalidToken)
async def invalid_backup(request,exc):
    return await http_error(request,HTTPException(400,'Не удалось расшифровать резервную копию.'))

@app.exception_handler(SQLAlchemyError)
async def db_error(request,exc):
    return HTMLResponse('Ошибка базы данных. Проверьте подключение и повторите операцию.',503)

@app.get('/login',response_class=HTMLResponse)
def login_page(request:Request,db=Depends(get_db)):
    return render(request,db,'login.html',register=False)

@app.post('/login')
def login(request:Request,username:str=Form(),password:str=Form(),token:str=Form(),db=Depends(get_db)):
    csrf(request,token); user=db.query(User).filter_by(username=username).first()
    if not user or not verify_password(password,user.password): return redirect(request,'/login','Неверный логин или пароль.')
    request.session.clear(); request.session['uid']=user.id; log(db,user.username,'Вход','Успешная авторизация'); db.commit()
    return redirect(request,'/')

@app.get('/register')
def register_page(request:Request,db=Depends(get_db)): return render(request,db,'login.html',register=True)

@app.post('/register')
def register(request:Request,username:str=Form(),password:str=Form(),token:str=Form(),db=Depends(get_db)):
    csrf(request,token)
    if not re.fullmatch(r'[A-Za-z0-9_]{3,40}',username) or len(password)<10 or len(password)>128: raise ValueError('Логин: 3–40 латинских букв, цифр или _. Пароль: 10–128 символов.')
    if db.query(User).filter_by(username=username).first(): raise ValueError('Логин уже занят.')
    db.add(User(username=username,password=hash_password(password),role='auditor')); log(db,username,'Регистрация','Назначена роль аудитора'); db.commit()
    return redirect(request,'/login','Учётная запись создана. Войдите в систему.')

@app.post('/logout')
def logout(request:Request,token:str=Form(),db=Depends(get_db)):
    csrf(request,token); user=require(request,db); log(db,user.username,'Выход','Завершение сессии'); db.commit(); request.session.clear(); return redirect(request,'/login')

@app.get('/')
def dashboard(request:Request,days:int=30,zone:str='',db=Depends(get_db)):
    require(request,db); days=days if days in (1,7,30,90) else 30
    return render(request,db,'dashboard.html',m=metrics(db,days,zone),days=days,zone=zone,zones=[z[0] for z in db.query(Reading.zone).distinct().order_by(Reading.zone)],snapshots=kv.all_snapshots(),storage_mode=kv.mode())

@app.get('/api/metrics')
def api_metrics(request:Request,days:int=30,zone:str='',db=Depends(get_db)):
    require(request,db); return metrics(db,min(365,max(1,days)),zone)

@app.get('/telemetry')
def telemetry(request:Request,zone:str='',q:str='',page:int=1,db=Depends(get_db)):
    require(request,db); query=db.query(Reading)
    if zone: query=query.filter_by(zone=zone)
    if q: query=query.filter(Reading.ts.contains(q))
    total=query.count(); page=max(1,min(page,max(1,math.ceil(total/100)))); items=query.order_by(Reading.ts.desc(),Reading.zone).offset((page-1)*100).limit(100).all()
    return render(request,db,'telemetry.html',items=items,total=total,page=page,pages=max(1,math.ceil(total/100)),zone=zone,q=q,zones=[x[0] for x in db.query(Reading.zone).distinct().order_by(Reading.zone)])

@app.post('/telemetry/import')
def upload(request:Request,token:str=Form(),file:UploadFile=File(),db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); csrf(request,token)
    raw=file.file.read(10_000_001)
    if len(raw)>10_000_000: raise ValueError('CSV должен быть не более 10 МБ.')
    with tempfile.NamedTemporaryFile(suffix='.csv') as f:
        f.write(raw); f.flush()
        try: n,skipped=import_readings(db,f.name)
        except UnicodeError: raise ValueError('CSV должен иметь кодировку UTF-8.')
    log(db,user.username,'Импорт телеметрии',f'Добавлено {n}, пропущено {skipped}'); db.commit(); snapshot(db)
    return redirect(request,'/telemetry',f'Импорт завершён: добавлено {n}, дубликатов {skipped}.')

@app.get('/assets')
def assets(request:Request,q:str='',category:str='',status:str='',sort:str='name',order:str='asc',min_mb:float=0,access_before:str='',db=Depends(get_db)):
    require(request,db); query=db.query(Asset).filter(Asset.status!='deleted')
    if q: query=query.filter(or_(Asset.name.ilike('%'+q+'%'),Asset.owner.ilike('%'+q+'%'),Asset.checksum.ilike('%'+q+'%')))
    if category: query=query.filter_by(category=category)
    if status: query=query.filter_by(status=status)
    if min_mb>0: query=query.filter(Asset.size>=min_mb*1e6)
    if access_before: query=query.filter(Asset.accessed<access_before)
    col=getattr(Asset,sort) if sort in ('name','size','accessed','modified','category') else Asset.name
    return render(request,db,'assets.html',items=query.order_by(desc(col) if order=='desc' else asc(col)).all(),q=q,category=category,status=status,sort=sort,order=order,min_mb=min_mb,access_before=access_before)

@app.post('/assets/scan')
def scan(request:Request,token:str=Form(),db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); csrf(request,token)
    try: count=inventory(db)
    except OSError: raise ValueError('Каталог источника недоступен.')
    retention(db,user.username); return finish(db,request,user,'Инвентаризация',f'Обработано {count} файлов','/assets')

@app.get('/assets/new')
def new_asset(request:Request,db=Depends(get_db)):
    require(request,db,('admin','engineer')); return render(request,db,'asset_form.html',asset=None)

@app.get('/assets/{id}/edit')
def edit_asset(id:int,request:Request,db=Depends(get_db)):
    require(request,db,('admin','engineer')); a=db.get(Asset,id)
    if not a or a.status=='deleted': raise HTTPException(404,'Объект не найден')
    return render(request,db,'asset_form.html',asset=a)

@app.post('/assets/save')
def save_asset(request:Request,token:str=Form(),id:int=Form(0),name:str=Form(),category:str=Form(),owner:str=Form(),size:int=Form(),checksum:str=Form(),family:str=Form(),accessed:str=Form(),db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); csrf(request,token)
    if not name.strip() or len(name)>200 or not owner.strip() or len(owner)>100 or len(family)>200 or category not in CATEGORIES or not 0<size<2**63 or not re.fullmatch('[a-fA-F0-9]{64}',checksum): raise ValueError('Проверьте название, владельца, объём, категорию и SHA-256.')
    accessed=datetime.fromisoformat(accessed).isoformat(sep=' ',timespec='seconds')
    if accessed>now(): raise ValueError('Дата обращения не может быть в будущем.')
    exists=db.query(Asset).filter_by(name=name).first()
    if exists and exists.id!=id: raise ValueError('Имя объекта уже существует.')
    a=db.get(Asset,id) if id else None
    if id and (not a or a.status=='deleted'): raise HTTPException(404,'Объект не найден')
    values=dict(name=name,category=category,owner=owner,size=size,checksum=checksum.lower(),family=family or name,accessed=accessed,modified=now())
    if a:
        for k,v in values.items(): setattr(a,k,v)
    else: db.add(Asset(created=now(),status='active',origin='manual',**values))
    return finish(db,request,user,'Редактирование' if id else 'Добавление',name,'/assets')

@app.post('/assets/{id}/action')
def asset_action(id:int,request:Request,token:str=Form(),action:str=Form(),confirm:str=Form(''),db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); csrf(request,token); a=db.get(Asset,id)
    if not a or a.status=='deleted': raise HTTPException(404,'Объект не найден')
    if action=='delete':
        if user.role!='admin' or confirm!='DELETE' or a.status!='archived': raise HTTPException(403,'Удаление архивного объекта требует администратора и подтверждения DELETE.')
        if age(a.modified)<int(settings(db)['retention_'+a.category]): raise ValueError('Срок хранения ещё не истёк.')
        a.status='deleted' # безопасное логическое удаление, источник не уничтожается
    elif action=='archive': a.status='archived'
    elif action=='restore': a.status='active'
    else: raise ValueError('Неизвестная операция')
    return finish(db,request,user,{'delete':'Логическое удаление','archive':'Архивирование','restore':'Возврат из архива'}[action],a.name,'/assets')

@app.get('/ecology')
def ecology(request:Request,db=Depends(get_db)):
    require(request,db); return render(request,db,'ecology.html',m=metrics(db))

@app.get('/settings')
def settings_page(request:Request,db=Depends(get_db)):
    require(request,db,('admin','engineer')); return render(request,db,'settings.html',s=settings(db))

@app.post('/settings')
async def settings_save(request:Request,db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); form=await request.form(); csrf(request,str(form.get('token','')))
    for key in DEFAULTS:
        try: value=float(form[key])
        except (ValueError,TypeError,KeyError): raise ValueError('Все параметры должны быть числовыми.')
        if not math.isfinite(value) or value<0 or value>1e9 or (key=='pue_target' and value<1) or ((key.startswith('retention_') or key=='dark_days') and (value<1 or not value.is_integer())): raise ValueError('Недопустимый параметр: '+key)
        row=db.get(Setting,key); row.value=str(int(value) if key.startswith('retention_') or key=='dark_days' else value)
    n=retention(db,user.username); return finish(db,request,user,'Настройка правил',f'Автоархивировано {n}','/settings')

@app.post('/retention')
def run_retention(request:Request,token:str=Form(),db=Depends(get_db)):
    user=require(request,db,('admin','engineer')); csrf(request,token); n=retention(db,user.username); return finish(db,request,user,'Проверка retention',f'Архивировано {n}','/assets')

@app.get('/backups')
def backups(request:Request,db=Depends(get_db)):
    require(request,db,('admin',)); return render(request,db,'backups.html',items=backup_list())

@app.post('/backups/create')
def backup_create(request:Request,token:str=Form(),kind:str=Form(),db=Depends(get_db)):
    user=require(request,db,('admin',)); csrf(request,token); b=create_backup(db,kind); return finish(db,request,user,'Резервная копия',b['name'],'/backups',False)

@app.post('/backups/{name}/action')
def backup_action(name:str,request:Request,token:str=Form(),action:str=Form(),confirm:str=Form(''),db=Depends(get_db)):
    user=require(request,db,('admin',)); csrf(request,token)
    try:
        if action=='verify':
            data=restore_payload(name); return redirect(request,'/backups',f'Целостность подтверждена: {sum(map(len,data.values()))} записей в восстановленном снимке.')
        if action!='restore' or confirm!='RESTORE': raise ValueError('Введите RESTORE для подтверждения восстановления.')
        actor=user.username; n=restore_backup(db,name); log(db,actor,'Восстановление',f'{name}: {n} записей'); db.commit(); snapshot(db); request.session.clear(); return redirect(request,'/login','Копия восстановлена. Войдите заново.')
    except OSError: raise ValueError('Файл резервной копии не найден или недоступен.')

@app.get('/users')
def users(request:Request,db=Depends(get_db)):
    require(request,db,('admin',)); return render(request,db,'users.html',items=db.query(User).order_by(User.id).all())

@app.post('/users/{id}/role')
def change_role(id:int,request:Request,token:str=Form(),role:str=Form(),db=Depends(get_db)):
    actor=require(request,db,('admin',)); csrf(request,token); u=db.get(User,id)
    if not u or role not in ROLES: raise ValueError('Пользователь или роль не найдены.')
    if u.id==actor.id: raise ValueError('Нельзя изменить собственную роль.')
    u.role=role; return finish(db,request,actor,'Изменение роли',f'{u.username}: {role}','/users',False)

@app.get('/audit')
def audit(request:Request,q:str='',db=Depends(get_db)):
    require(request,db); query=db.query(Audit)
    if q: query=query.filter(or_(Audit.actor.ilike('%'+q+'%'),Audit.action.ilike('%'+q+'%'),Audit.details.ilike('%'+q+'%')))
    return render(request,db,'audit.html',items=query.order_by(Audit.id.desc()).all(),q=q)

@app.get('/report.csv')
def report(request:Request,days:int=30,zone:str='',db=Depends(get_db)):
    require(request,db); m=metrics(db,min(365,max(1,days)),zone); out=io.StringIO(); w=csv.writer(out,delimiter=';'); w.writerow(['Показатель','Значение']);
    for k in ('total','it','cooling','other','pue','peak','cost','co2','index','volume','duplicate_pct','dark_pct','candidate_bytes','energy_saving','saving_cost','storage_energy','storage_saving'): w.writerow([k,m[k]])
    return StreamingResponse(iter(['\ufeff'+out.getvalue()]),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=dc_report.csv'})

@app.get('/about')
def about(request:Request,db=Depends(get_db)):
    require(request,db); return render(request,db,'about.html',**{k:os.getenv(k.upper(),v) for k,v in {'author_name':'Указать ФИО','author_group':'Указать группу','author_email':'Указать email','author_experience':'Указать опыт работы','author_dates':'Указать фактический период разработки'}.items()})
