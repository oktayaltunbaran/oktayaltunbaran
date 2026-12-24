#!/data/data/com.termux/files/usr/bin/bash
# Kodu gunceller: git pull -> duman testi -> tam test -> servisi yeniden baslat.
# Tum mantik bot/updater.py'de (python main.py guncelle ile ayni). Kirmizida durur; calisan bot eski kodla devam eder.
#   bash termux/update.sh            # yeni commit yoksa bota dokunmaz
#   bash termux/update.sh --zorla    # yine de test + yeniden baslat
#   bash termux/update.sh --duman    # yalniz hizli duman testi
set -euo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
PY=./.venv/bin/python
[ -x "$PY" ] || PY=python3
exec "$PY" -m bot guncelle "$@"
