#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v conda >/dev/null 2>&1; then
  echo 'Conda не найдена. Откройте терминал, где доступна команда conda.' >&2
  exit 1
fi
# изолированное окружение, не меняем base
if conda run -n bank_dc_monitor python -c 'import sys; assert sys.version_info[:2] == (3, 12)' >/dev/null 2>&1; then
  conda install -y -n bank_dc_monitor --override-channels -c conda-forge 'python=3.12' 'postgresql=16' 'redis-server>=7,<9' pip
else
  conda create -y -n bank_dc_monitor --no-default-packages --override-channels -c conda-forge 'python=3.12' 'postgresql=16' 'redis-server>=7,<9' pip
fi
conda run -n bank_dc_monitor python -m pip install -r requirements.txt
conda run -n bank_dc_monitor python -m pip check
echo 'Установка завершена. Выполните: conda activate bank_dc_monitor; python run_local.py'
