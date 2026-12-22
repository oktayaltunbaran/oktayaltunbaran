#!/data/data/com.termux/files/usr/bin/bash
# Kodu gunceller, testleri calistirir, servisi yeniden baslatir.
set -euo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
git pull --ff-only
# Sonuc ozeti + kirilan testlerin adi ve hata satiri (test ciktisi sonucu gizlemesin)
mkdir -p data
if ! ./.venv/bin/python -m unittest discover -s tests -t . >data/son-test.log 2>&1; then
  grep -E "^(FAIL|ERROR):|Error:|^Ran|^FAILED" data/son-test.log | tail -20
  echo "TESTLER BASARISIZ: servis yeniden baslatilmadi (eski kod calismaya devam ediyor). Tam kayit: data/son-test.log"
  exit 1
fi
grep -E "^Ran|^OK" data/son-test.log
if command -v sv >/dev/null 2>&1 && [ -d "$PREFIX/var/service/marginbot" ]; then sv -w 30 restart marginbot; sv status marginbot; fi
