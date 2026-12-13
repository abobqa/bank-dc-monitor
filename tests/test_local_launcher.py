import socket
import subprocess
import sys
import pytest
from run_local import free_port, secret, wait_ready, stop


def test_local_password_persists(tmp_path):
    p = tmp_path / 'password'
    value = secret(p)
    assert len(value) == 48
    assert secret(p) == value
    assert p.stat().st_mode & 0o777 == 0o600


def test_local_port_conflict():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        s.listen()
        with pytest.raises(RuntimeError, match='занят'):
            free_port(s.getsockname()[1])


def test_process_lifecycle(tmp_path):
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
    try:
        wait_ready(proc, lambda: True, tmp_path / 'log', timeout=1)
    finally:
        stop(proc)
    assert proc.poll() is not None
