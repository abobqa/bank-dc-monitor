import os
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import create_engine, String, Integer, BigInteger, Float, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

ROOT = Path(os.environ.get('DC_RUNTIME', Path(__file__).resolve().parents[1] / 'runtime')).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
SOURCE = ROOT / 'source'
SOURCE.mkdir(exist_ok=True)
BACKUPS = ROOT / 'backups'
BACKUPS.mkdir(exist_ok=True)
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://dc:dc_local_password@localhost:5432/dc_monitor")
engine = create_engine(DATABASE_URL, pool_pre_ping=True, **({"connect_args": {"check_same_thread": False}} if DATABASE_URL.startswith("sqlite") else {}))
Session = sessionmaker(bind=engine, expire_on_commit=False)

def now():
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat(sep=' ')

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = 'users'
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    password: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20))

class Asset(Base):
    __tablename__ = 'assets'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    category: Mapped[str] = mapped_column(String(40))
    size: Mapped[int] = mapped_column(BigInteger)
    owner: Mapped[str] = mapped_column(String(100))
    created: Mapped[str] = mapped_column(String(30))
    modified: Mapped[str] = mapped_column(String(30))
    accessed: Mapped[str] = mapped_column(String(30))
    checksum: Mapped[str] = mapped_column(String(64))
    family: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default='active')
    origin: Mapped[str] = mapped_column(String(40), default='manual')

class Reading(Base):
    __tablename__ = 'readings'
    __table_args__ = (UniqueConstraint('ts', 'zone'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[str] = mapped_column(String(30), index=True)
    zone: Mapped[str] = mapped_column(String(50))
    it: Mapped[float] = mapped_column(Float)
    cooling: Mapped[float] = mapped_column(Float)
    other: Mapped[float] = mapped_column(Float)
    load: Mapped[float] = mapped_column(Float)
    duration: Mapped[float] = mapped_column(Float, default=1)

class Setting(Base):
    __tablename__ = 'settings'
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text)

class Audit(Base):
    __tablename__ = 'audit'
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[str] = mapped_column(String(30))
    actor: Mapped[str] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(80))
    details: Mapped[str] = mapped_column(Text)

DEFAULTS = {'tariff': '7.5', 'carbon': '0.40', 'storage_kwh': '0.004', 'storage_cost': '2.5', 'dark_days': '90', 'pue_target': '1.5', 'peak_kw': '230', 'retention_logs': '30', 'retention_reports': '180', 'retention_backups': '90', 'retention_datasets': '365'}
CATEGORIES = {'logs':'Журналы', 'reports':'Отчёты', 'backups':'Резервные копии', 'datasets':'Наборы данных'}
ROLES = {'admin':'Администратор', 'engineer':'Инженер', 'auditor':'Аудитор'}

def settings(db):
    return {**DEFAULTS, **{r.key:r.value for r in db.query(Setting).all()}}

def log(db, actor, action, details):
    db.add(Audit(ts=now(), actor=actor, action=action, details=str(details)))

def rows(db, model):
    return [{c.name:getattr(r,c.name) for c in model.__table__.columns} for r in db.query(model).all()]
