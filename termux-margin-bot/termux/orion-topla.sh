#!/data/data/com.termux/files/usr/bin/bash
# ORION T2: Binance/OKX/Bybit trader oranlarini toplar. Saatte bir calistirin (crond).
# Kurulum ve zamanlama: README "ORION trader verisi toplayicisi". Botu etkilemez; emir gondermez.
set -uo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p data/logs
{ date '+%F %T'; nice -n 10 ./.venv/bin/python -m orion topla 2>&1 | tail -15; } >> data/logs/orion-topla.log
