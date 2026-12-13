"""Локальный запуск без Docker: отдельные PostgreSQL и Redis, затем FastAPI."""
import contextlib
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
ROOT = PROJECT / 'runtime' / 'native'
PG_PORT, REDIS_PORT, WEB_PORT = 55432, 56379, 8000


def executable(name):
    # приоритет активного окружения Python, а не случайных системных сервисов
    candidate = Path(sys.prefix) / 'bin' / name
    found = str(candidate) if candidate.is_file() else shutil.which(name)
    if not found:
        raise RuntimeError(f'Не найден {name}. Выполните bash setup_local.sh и conda activate bank_dc_monitor.')
    return found


def secret(path):
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as f:
            f.write(secrets.token_hex(24))
    except FileExistsError:
        pass
    return path.read_text().strip()


def free_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError as exc:
            raise RuntimeError(f'Порт {port} занят. Остановите предыдущий запуск или другой сервис.') from exc


def wait_ready(proc, check, log, timeout=60):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if proc.poll() is not None:
            break
        if check():
            return
        time.sleep(0.5)
    raise RuntimeError(f'Сервис не запустился. Подробности: {log}')


def stop(proc, sig=signal.SIGTERM):
    if proc.poll() is not None:
        return
    proc.send_signal(sig)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def launch(cmd, log, env):
    with log.open('ab') as out:
        return subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=PROJECT, start_new_session=True)


def main():
    import fcntl
    import psycopg
    import redis
    os.chdir(PROJECT)
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / 'launch.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Приложение уже запускается или работает в другом терминале.') from exc
        for port in (PG_PORT, REDIS_PORT, WEB_PORT):
            free_port(port)
        initdb, postgres, redis_server = map(executable, ('initdb', 'postgres', 'redis-server'))
        pgdir, redisdir = ROOT / 'postgres', ROOT / 'redis'
        redisdir.mkdir(exist_ok=True, mode=0o700)
        pgpassfile, redispassfile = ROOT / 'postgres.password', ROOT / 'redis.password'
        pgpass, redispass = secret(pgpassfile), secret(redispassfile)
        env = os.environ.copy()
        # локальные сервисы не используют настройки подключения из Docker или shell
        env.update(DATABASE_URL=f'postgresql+psycopg://dc:{pgpass}@127.0.0.1:{PG_PORT}/dc_monitor',
                   REDIS_URL=f'redis://:{redispass}@127.0.0.1:{REDIS_PORT}/0',
                   DC_RUNTIME=str(ROOT / 'appdata'), PYTHONUNBUFFERED='1')
        # .env общий с Docker; переносим только сведения об авторе, без исполнения shell-кода
        if (PROJECT / '.env').exists():
            for line in (PROJECT / '.env').read_text(encoding='utf-8').splitlines():
                key, sep, val = line.strip().partition('=')
                if sep and key in ('AUTHOR_NAME','AUTHOR_GROUP','AUTHOR_EMAIL','AUTHOR_EXPERIENCE','AUTHOR_DATES'):
                    env[key] = val.strip().strip('"\'')
        if not (pgdir / 'PG_VERSION').exists():
            print('Первичная настройка PostgreSQL...', flush=True)
            subprocess.run([initdb, '-D', str(pgdir), '-U', 'dc', '--auth=scram-sha-256',
                            '--pwfile='+str(pgpassfile), '--encoding=UTF8', '--locale=C'], check=True, env=env)
        elif (pgdir / 'PG_VERSION').read_text().strip() != '16':
            raise RuntimeError('Локальные данные созданы другой версией PostgreSQL. Нужен PostgreSQL 16.')
        cfg = redisdir / 'redis.conf'
        fd = os.open(cfg, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            # redis получает рабочую папку через cwd/dir, без интерпретации пути как shell
            quoted_dir = '"' + str(redisdir).replace('\\', '\\\\').replace('"', '\\"') + '"'
            f.write(f'bind 127.0.0.1\nprotected-mode yes\nport {REDIS_PORT}\n'
                    f'daemonize no\ndir {quoted_dir}\nappendonly yes\nrequirepass {redispass}\n')
        pglog, rlog = ROOT / 'postgres.log', ROOT / 'redis.log'
        with contextlib.ExitStack() as stack:
            pg = launch([postgres, '-D', str(pgdir), '-h', '127.0.0.1', '-p', str(PG_PORT),
                         '-c', 'unix_socket_directories=', '-c', 'shared_buffers=64MB', '-c', 'max_connections=30'], pglog, env)
            stack.callback(stop, pg, signal.SIGINT)  # fast shutdown PostgreSQL
            def connect_pg(database='postgres'):
                return psycopg.connect(host='127.0.0.1', port=PG_PORT, user='dc', password=pgpass,
                                       dbname=database, connect_timeout=2, autocommit=True)
            def pg_ready():
                try:
                    with connect_pg() as conn:
                        conn.execute('SELECT 1')
                    return True
                except psycopg.OperationalError:
                    return False
            wait_ready(pg, pg_ready, pglog)
            with connect_pg() as conn:
                if not conn.execute("SELECT 1 FROM pg_database WHERE datname = 'dc_monitor'").fetchone():
                    conn.execute('CREATE DATABASE dc_monitor')
            print(f'PostgreSQL готов (порт {PG_PORT}).', flush=True)
            rproc = launch([redis_server, str(cfg)], rlog, env)
            stack.callback(stop, rproc)
            r = redis.Redis.from_url(env['REDIS_URL'], socket_connect_timeout=1, socket_timeout=1)
            stack.callback(r.close)
            def redis_ready():
                try:
                    return r.ping()
                except redis.RedisError:
                    return False
            wait_ready(rproc, redis_ready, rlog)
            print(f'Redis готов (порт {REDIS_PORT}). Применяем миграции...', flush=True)
            subprocess.run([sys.executable, '-m', 'alembic', 'upgrade', 'head'], check=True, env=env)
            print(f'Запуск FastAPI: http://localhost:{WEB_PORT} (остановка: Ctrl+C)', flush=True)
            web = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1',
                                    '--port', str(WEB_PORT)], env=env, start_new_session=True)
            stack.callback(stop, web, signal.SIGINT)
            while web.poll() is None:
                if pg.poll() is not None or rproc.poll() is not None:
                    raise RuntimeError(f'Остановилась база данных. Проверьте логи в {ROOT}.')
                time.sleep(0.5)
            if web.returncode:
                raise RuntimeError(f'FastAPI завершился с кодом {web.returncode}.')


def shutdown_signal(signum, frame):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, shutdown_signal)
    signal.signal(signal.SIGHUP, shutdown_signal)
    try:
        main()
    except KeyboardInterrupt:
        print('\nСервисы остановлены; данные сохранены.')
    except (RuntimeError, OSError, subprocess.CalledProcessError, ImportError) as exc:
        print(f'Ошибка локального запуска: {exc}', file=sys.stderr)
        sys.exit(1)
