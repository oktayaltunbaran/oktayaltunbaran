#!/usr/bin/env python3
"""Kisisel kripto islem terminali — tek giris noktasi.

    python main.py            -> botu baslatir (Telegram + izleme; mobil panel eklendiginde o da)
    python main.py check      -> yapilandirma ve baglanti testi
    python main.py backtest ETH 365
    python main.py chatid | ayar-guncelle

Ortam incelemesi icin: bash termux/doctor.sh
"""

import sys

from bot.__main__ import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
