#!/usr/bin/env python3
"""Kisisel kripto islem terminali — tek giris noktasi.

    python main.py            -> botu baslatir (Telegram + izleme; mobil panel eklendiginde o da)
    python main.py check      -> yapilandirma ve baglanti testi
    python main.py backtest ETH 365
    python main.py chatid | ayar-guncelle

Ortam incelemesi icin: bash termux/doctor.sh
"""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
VENV_PY = VENV / "bin" / "python"

# `python main.py` sistem Python'u ile calistirilirsa, kurulumun yaptigi .venv'e gec
# (ccxt vb. orada kurulu). Sabit yol, kabuk yok.
if VENV_PY.exists() and Path(sys.prefix).resolve() != VENV.resolve():
    os.execv(str(VENV_PY), [str(VENV_PY), str(HERE / "main.py"), *sys.argv[1:]])  # nosec B606

sys.path.insert(0, str(HERE))
from bot.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
