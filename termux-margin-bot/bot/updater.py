"""Tek komut guncelleme (S2) + hizli duman testi (S6).

    python main.py guncelle [--zorla]   (termux/update.sh bunun ince sarmalayicisi)
    python main.py guncelle --duman     -> yalniz duman testini kos (git/servis yok)

Akis: git pull --ff-only -> duman testi (tests/smoke_list.txt) -> tam paket (data/son-test.log)
-> yesilse `sv -w 30 restart marginbot` + `sv status`. Herhangi bir adim kirmiziysa DURUR ve servis
yeniden baslatilmaz: calisan bot eski kodla devam eder. En son satir her zaman tek satirlik ozettir.

Guvenlik: komutlar sabit arguman listeleri, shell=False, programlar tam yola cozulur. Testler
`runner` ve `which` enjekte eder; gercek git/sv calistirmaz.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - yalniz sabit arguman listeleri, shell=False
import sys
import time
from pathlib import Path

SERVICE = "marginbot"
UNFINISHED = Path("data") / "guncelleme-yarim"  # icinde calisan (eski) botun surumu; guncelleme bitince silinir
SMOKE_FILE = Path("tests") / "smoke_list.txt"
PULL_TIMEOUT = 180
SMOKE_TIMEOUT = 300
FULL_TIMEOUT = 1800
SV_TIMEOUT = 60
FAIL_RE = re.compile(r"^(FAIL|ERROR):|Error:|^Ran |^FAILED")
RAN_RE = re.compile(r"^Ran (\d+) tests? in", re.M)


def run(args, cwd, timeout):
    """Varsayilan calistirici: (cikis kodu, birlesik cikti)."""
    p = subprocess.run(args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,  # nosec B603
                       timeout=timeout, check=False, text=True, errors="replace")
    return p.returncode, p.stdout or ""


def read_smoke_list(path) -> list[str]:
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(line)
    return names


def python_for(root: Path) -> str:
    venv = root / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def _ran(text: str) -> int:
    m = RAN_RE.search(text)
    return int(m.group(1)) if m else 0


def _fail_lines(text: str, n: int = 20) -> list[str]:
    return [ln for ln in text.splitlines() if FAIL_RE.search(ln)][-n:]


class _Stop(Exception):
    pass


class _Ctx:
    def __init__(self, root, runner, out):
        self.root, self.runner, self.out = Path(root), runner, out

    def say(self, msg):
        print(msg, file=self.out, flush=True)

    def call(self, args, timeout):
        try:
            return self.runner(list(args), self.root, timeout)
        except Exception as e:  # noqa: BLE001 - zaman asimi / bulunamayan program: guncelleme durur
            return 125, f"{args[0]} çalıştırılamadı: {type(e).__name__}: {e}\n"

    def tests(self, label, args, log_name, timeout):
        """Testleri kosar, gunluge yazar; (ok, test sayisi, sure, cikti)."""
        t0 = time.monotonic()
        rc, text = self.call(args, timeout)
        dt = time.monotonic() - t0
        try:
            (self.root / "data").mkdir(parents=True, exist_ok=True)
            (self.root / "data" / log_name).write_text(text, encoding="utf-8")
        except OSError as e:
            self.say(f"uyarı: data/{log_name} yazılamadı ({e})")
        n = _ran(text)
        return rc == 0, n, dt, text


def _smoke(c: _Ctx, py: str) -> int:
    try:
        names = read_smoke_list(c.root / SMOKE_FILE)
    except OSError:
        raise _Stop("duman listesi okunamadı (tests/smoke_list.txt)") from None
    if not names:
        raise _Stop("duman listesi boş (tests/smoke_list.txt)")
    c.say(f"==> Duman testi ({len(names)} kalem)")
    ok, n, dt, text = c.tests("duman", [py, "-m", "unittest", "-q", *names], "son-duman.log", SMOKE_TIMEOUT)
    if not ok:
        for ln in _fail_lines(text):
            c.say("  " + ln)
        raise _Stop(f"duman testi kırmızı ({dt:.0f} sn), servis yeniden başlatılmadı. Kayıt: data/son-duman.log")
    c.say(f"duman testi OK: {n} test, {dt:.1f} sn")
    return n


def duman(root, runner=run, out=None) -> int:
    """Yalniz duman testi (git/servis yok)."""
    c = _Ctx(root, runner, out or sys.stdout)
    try:
        _smoke(c, python_for(c.root))
    except _Stop as e:
        c.say(f"DUMAN TESTİ DURDU: {e}")
        return 1
    return 0


def guncelle(root, force=False, runner=run, out=None, prefix=None, which=shutil.which) -> int:
    c = _Ctx(root, runner, out or sys.stdout)
    try:
        summary = _guncelle(c, force, prefix if prefix is not None else os.environ.get("PREFIX", ""), which)
    except _Stop as e:
        c.say(f"GÜNCELLEME DURDU: {e}")
        return 1
    c.say(f"GÜNCELLEME TAMAM: {summary}")
    return 0


def _head(c: _Ctx, git: str) -> str:
    rc, text = c.call([git, "rev-parse", "HEAD"], 30)
    h = text.strip().splitlines()[-1].strip() if text.strip() else ""
    if rc != 0 or not re.fullmatch(r"[0-9a-f]{7,64}", h):
        raise _Stop("git sürümü okunamadı (git deposu değil mı?)")
    return h


def _guncelle(c: _Ctx, force: bool, prefix: str, which) -> str:
    git = which("git")
    if not git:
        raise _Stop("git bulunamadı (pkg install git)")
    old = _head(c, git)
    c.say("==> git pull --ff-only")
    rc, text = c.call([git, "pull", "--ff-only"], PULL_TIMEOUT)
    for ln in text.strip().splitlines()[-8:]:
        c.say("  " + ln)
    if rc != 0:
        raise _Stop("git pull başarısız (yerel değişiklik ya da ağ?); kod değişmedi, bot dokunulmadı")
    new = _head(c, git)
    mark = c.root / UNFINISHED
    if old == new and mark.exists():  # kod inmis ama test kirmizi / islem yarida kalmis: calisan bot hala eski
        old = mark.read_text(encoding="utf-8").strip() or old
        c.say(f"önceki güncelleme tamamlanmamış ({old[:7]} -> {new[:7]}): tam akış")
        force = True
    o, n = old[:7], new[:7]
    if old == new:
        if not force:
            return f"{o}, zaten güncel, bot dokunulmadı (yine de test + yeniden başlatma: guncelle --zorla)"
        c.say(f"zaten güncel ({o}); --zorla: tam akış")
    else:
        rc, text = c.call([git, "rev-list", "--count", f"{old}..{new}"], 30)
        cnt = text.strip() if rc == 0 and text.strip().isdigit() else "?"
        c.say(f"{cnt} yeni commit: {o} -> {n}")
        if not mark.exists():
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(old, encoding="utf-8")

    py = python_for(c.root)
    _smoke(c, py)
    c.say("==> Tam test paketi")
    ok, total, dt, text = c.tests("tam", [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                                  "son-test.log", FULL_TIMEOUT)
    if not ok:
        for ln in _fail_lines(text):
            c.say("  " + ln)
        c.say("TESTLER BAŞARISIZ: servis yeniden başlatılmadı (eski kod çalışmaya devam ediyor). "
              "Tam kayıt: data/son-test.log")
        raise _Stop(f"tam test kırmızı ({o} -> {n}), eski kod çalışmaya devam ediyor")
    c.say(f"tam test OK: {total} test, {dt:.0f} sn")

    sv = which("sv")
    svc = Path(prefix) / "var" / "service" / SERVICE if prefix else None
    if not sv or svc is None or not svc.is_dir():
        mark.unlink(missing_ok=True)
        return f"{o} -> {n}, {total} test OK, servis kurulu değil: botu elle yeniden başlatın"
    c.say(f"==> sv -w 30 restart {SERVICE}")
    rc, text = c.call([sv, "-w", "30", "restart", SERVICE], SV_TIMEOUT)
    for ln in text.strip().splitlines()[-3:]:
        c.say("  " + ln)
    _, st = c.call([sv, "status", SERVICE], 30)
    for ln in st.strip().splitlines()[-3:]:
        c.say("  " + ln)
    if rc != 0:
        raise _Stop(f"servis yeniden başlatılamadı (sv çıkış {rc}); kontrol: sv status {SERVICE}")
    mark.unlink(missing_ok=True)
    return f"{o} -> {n}, {total} test OK, bot yeniden başladı"


def main(args) -> int:
    root = Path(__file__).resolve().parent.parent
    args = list(args)
    if "--duman" in args:
        return duman(root)
    bad = [a for a in args if a != "--zorla"]
    if bad:
        print(f"Bilinmeyen seçenek: {' '.join(bad)}  (kullanım: guncelle [--zorla] | guncelle --duman)")
        return 2
    return guncelle(root, force="--zorla" in args)
