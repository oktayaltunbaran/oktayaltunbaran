#!/data/data/com.termux/files/usr/bin/bash
# Ortam inceleme araci: telefonun ve Termux'un bot + mobil panel icin uygunlugunu raporlar.
# Kullanim:  bash termux/doctor.sh        (ciktiyi kopyalayip gelistiriciye gonderin)
# Hicbir sey KURMAZ veya DEGISTIRMEZ; .env icerigini/anahtarlari YAZDIRMAZ.
set -u

BOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ok()   { printf "  [OK]   %s\n" "$*"; }
warn() { printf "  [UYARI] %s\n" "$*"; }
bad()  { printf "  [HATA] %s\n" "$*"; }
hdr()  { printf "\n== %s ==\n" "$*"; }

echo "TERMUX ORTAM RAPORU  $(date -u '+%Y-%m-%d %H:%M UTC')"

hdr "Cihaz"
if command -v getprop >/dev/null 2>&1; then
  echo "  Android: $(getprop ro.build.version.release) (SDK $(getprop ro.build.version.sdk))"
  echo "  Model:   $(getprop ro.product.manufacturer) $(getprop ro.product.model)"
else
  warn "getprop yok (Termux disinda mi calisiyor?)"
fi
echo "  Mimari:  $(uname -m)   Cekirdek: $(nproc 2>/dev/null || echo ?)"
awk '/MemTotal/ {printf "  RAM:     %.1f GB toplam\n", $2/1048576} /MemAvailable/ {printf "           %.1f GB bos\n", $2/1048576}' /proc/meminfo 2>/dev/null
df -h "$HOME" 2>/dev/null | awk 'NR==2 {print "  Depolama ("$6"): "$4" bos / "$2}'

hdr "Termux"
echo "  Surum:   ${TERMUX_VERSION:-bilinmiyor}   Kaynak: ${TERMUX_APK_RELEASE:-bilinmiyor}"
case "${TERMUX_APK_RELEASE:-}" in
  F_DROID|GITHUB) ok "Termux F-Droid/GitHub surumu" ;;
  GOOGLE_PLAY_STORE) warn "Play Store surumu: eklentiler (Boot/API) ayni kaynaktan kurulmali" ;;
  *) warn "Termux kaynagi tespit edilemedi" ;;
esac
[ -d "$HOME/.termux/boot" ] && ok "Termux:Boot klasoru var" || warn "$HOME/.termux/boot yok (otomatik baslatma kurulmamis)"
command -v termux-wake-lock >/dev/null && ok "termux-wake-lock mevcut" || warn "termux-wake-lock yok"
command -v termux-battery-status >/dev/null && ok "Termux:API komutlari mevcut" || echo "  [BILGI] Termux:API yok (zorunlu degil)"
command -v sv >/dev/null && ok "termux-services (sv) mevcut" || warn "termux-services yok (arka plan servisi icin gerekli)"

hdr "Python"
PY="$BOT_DIR/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python || true)"
if [ -n "$PY" ]; then
  echo "  Python:  $("$PY" -V 2>&1)  ($PY)"
  "$PY" - <<'EOF'
import importlib
import importlib.util
if importlib.util.find_spec("orjson"):
    print("  [UYARI] orjson kurulu: bilinen guvenlik acigi var, ccxt onu kullanir -> pip uninstall -y orjson")
else:
    print("  [OK]   orjson yok (ccxt guvenli stdlib json kullanir)")
for name in ("ccxt", "requests", "cryptography", "numpy", "pandas", "fastapi", "pydantic", "uvicorn", "starlette"):
    try:
        m = importlib.import_module(name)
        print(f"  [OK]   {name} {getattr(m, '__version__', '')}")
    except Exception as e:
        print(f"  [--]   {name} kurulu degil ({type(e).__name__})")
EOF
else
  bad "python bulunamadi"
fi

hdr "Termux deposunda hazir derlenmis paketler (pip'te derleme gerektirenler)"
if command -v apt-cache >/dev/null; then
  for p in python-numpy python-pandas python-pydantic-core python-cryptography rust; do
    v=$(apt-cache policy "$p" 2>/dev/null | awk '/Candidate:/ {print $2}')
    if [ -n "$v" ] && [ "$v" != "(none)" ]; then ok "$p $v (pkg install ile hazir)"; else warn "$p depoda yok"; fi
  done
  echo "  (Liste eskiyse once: pkg update)"
else
  warn "apt-cache yok"
fi

hdr "Ag erisimi"
if [ -n "${PY:-}" ]; then
  "$PY" - <<'EOF'
import time
try:
    import requests
except Exception:
    print("  [HATA] requests yok; once: bash termux/install.sh")
    raise SystemExit
hosts = {
    "Binance vadeli": "https://fapi.binance.com/fapi/v1/time",
    "Bybit": "https://api.bybit.com/v5/market/time",
    "OKX": "https://www.okx.com/api/v5/public/time",
    "Telegram": "https://api.telegram.org",
    "CoinGecko": "https://api.coingecko.com/api/v3/ping",
    "GoPlus": "https://api.gopluslabs.io/api/v1/supported_chains",
    "DexScreener": "https://api.dexscreener.com/latest/dex/search?q=btc",
}
for name, url in hosts.items():
    t = time.time()
    try:
        r = requests.get(url, timeout=10)
        ms = (time.time() - t) * 1000
        tag = "[OK]  " if r.status_code < 400 else "[UYARI]"
        extra = ""
        if name == "Binance vadeli" and r.ok:
            skew = r.json()["serverTime"] / 1000 - (t + time.time()) / 2
            extra = f" saat farki {skew:+.1f} sn" + (" (UYARI: >2 sn, otomatik saati acin)" if abs(skew) > 2 else "")
        if r.status_code in (403, 451):
            extra += " (bolge kisitlamasi olabilir)"
        print(f"  {tag} {name}: HTTP {r.status_code}, {ms:.0f} ms{extra}")
    except Exception as e:
        print(f"  [HATA] {name}: {type(e).__name__}")
EOF
fi

hdr "Mobil panel portu"
if [ -n "${PY:-}" ]; then
  "$PY" - <<'EOF'
import socket
for port in (8000, 8080):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        print(f"  [OK]   127.0.0.1:{port} bos (panel burada calisabilir)")
    except OSError:
        print(f"  [UYARI] 127.0.0.1:{port} kullanimda")
    finally:
        s.close()
EOF
fi

hdr "Bot"
if [ -f "$BOT_DIR/.env" ]; then
  perm=$(stat -c %a "$BOT_DIR/.env" 2>/dev/null)
  [ "$perm" = "600" ] && ok ".env var, izin 600" || warn ".env izni $perm (600 olmali: chmod 600 .env)"
  grep -q '^TELEGRAM_BOT_TOKEN=.\+' "$BOT_DIR/.env" && ok "Telegram token tanimli" || warn "Telegram token bos"
  m=$(grep '^MODE=' "$BOT_DIR/.env" | cut -d= -f2); echo "  Mod: ${m:-?}"
else
  warn ".env yok"
fi
if [ -d "$BOT_DIR/.git" ] || git -C "$BOT_DIR" rev-parse >/dev/null 2>&1; then
  echo "  Kod surumu: $(git -C "$BOT_DIR" log -1 --format='%h %cd' --date=short 2>/dev/null)"
else
  warn "git deposu degil (guncelleme icin git'e gecin)"
fi
if [ -f "$BOT_DIR/data/bot.lock" ] && command -v flock >/dev/null; then
  if flock -n "$BOT_DIR/data/bot.lock" true 2>/dev/null; then echo "  Bot su an calismiyor"; else ok "Bot calisiyor (kilit dolu)"; fi
fi
command -v sv >/dev/null && sv status marginbot 2>/dev/null | sed 's/^/  Servis: /'

printf "\nBu ciktinin tamamini kopyalayip gonderin. (Anahtar/token icermez.)\n"
