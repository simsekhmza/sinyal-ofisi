#!/usr/bin/env python3
"""
Modeli Mac'te egitip sunucuya gonderir. Sunucudaki robot yeni modeli kendiliginden yukler (yeniden baslatma gerekmez).
Mac 48 saat model gondermezse sunucu yine kendisi egitmeye baslar; yani Mac kapali kalsa da bir sey bozulmaz.

Ilk kurulum (bir kez):
    python3 -m venv ~/sinyal-venv && source ~/sinyal-venv/bin/activate
    pip install pandas numpy requests lightgbm        # lightgbm hata verirse once: brew install libomp
    ssh-copy-id root@SUNUCU_IP                         # sifresiz ssh (sifreyi bir kez siz girersiniz)

Elle calistirma:
    python mac_egit.py --sunucu SUNUCU_IP
Her gece 03:30'da otomatik (Mac acik ya da uykudan uyanmissa):
    python mac_egit.py --sunucu SUNUCU_IP --zamanla
Zamanlamayi kaldirmak:
    python mac_egit.py --zamanla-kaldir
"""
import argparse, json, os, plistlib, subprocess, sys, time
import requests

import bot
import ml

KOK = os.path.dirname(os.path.abspath(__file__))
ETIKET = "com.sinyalofisi.egitim"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{ETIKET}.plist")


def kos(komut, kontrol=True):
    print("$", " ".join(komut)); return subprocess.run(komut, check=kontrol)


def varliklar(web):
    """Canli robotun su an takip ettigi 26 varlik (sayfadaki state.json'dan)."""
    j = requests.get(web.rstrip("/") + "/state.json", timeout=20).json()
    piyasa = {s: p for s, _, p in bot.VARLIKLAR}
    return [(a["symbol"], a.get("name", a["symbol"]), piyasa.get(a["symbol"], "spot")) for a in j["assets"] if a.get("symbol")]


def calistir(a):
    hedef = f"{a.kullanici}@{a.sunucu}"; uzak = a.uzak.rstrip("/")
    os.makedirs(os.path.join(KOK, "data", "emir"), exist_ok=True)
    # 1) sunucunun biriktirdigi emir defteri kaydini al (14 gun birikince modele girer)
    kos(["rsync", "-az", f"{hedef}:{uzak}/data/emir/", os.path.join(KOK, "data", "emir") + "/"], kontrol=False)
    # 2) egit (veri Binance'ten dogrudan Mac'e iner; ilk sefer birkac dakika surer, sonra onbellekten)
    liste = varliklar(f"http://{a.sunucu}:{a.port}")
    print(f"{len(liste)} varlik ile egitim basliyor...")
    t0 = time.time(); meta = ml.egit(liste, kaynak="mac")
    print(f"egitim {time.time() - t0:.0f} sn, test AUC {meta['test']['auc']}, kullanilan coin "
          f"{sum(1 for c in meta['coinler'].values() if c['kullan'])}/{len(meta['coinler'])}")
    # 3) gonder: once gecici adla, sonra tek hamlede yerine koy. Meta en son tasinir; robot onu gorunce modeli yukler.
    kos(["scp", "-q", ml.MODEL, f"{hedef}:{uzak}/data/model.txt.yeni"])
    kos(["scp", "-q", ml.META, f"{hedef}:{uzak}/data/model_meta.json.yeni"])
    kos(["ssh", hedef, f"cd {uzak}/data && mv model.txt.yeni model.txt && mv model_meta.json.yeni model_meta.json "
                       f"&& chown sinyal:sinyal model.txt model_meta.json"])
    print("Model sunucuya gonderildi. Robot bir dakika icinde yukler.")


def zamanla(a):
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    log = os.path.join(KOK, "data", "mac_egit.log")
    p = {"Label": ETIKET, "WorkingDirectory": KOK,
         "ProgramArguments": [sys.executable, os.path.abspath(__file__), "--sunucu", a.sunucu, "--kullanici", a.kullanici,
                              "--uzak", a.uzak, "--port", str(a.port)],
         "StartCalendarInterval": {"Hour": 3, "Minute": 30}, "StandardOutPath": log, "StandardErrorPath": log}
    with open(PLIST, "wb") as f: plistlib.dump(p, f)
    kos(["launchctl", "unload", PLIST], kontrol=False); kos(["launchctl", "load", PLIST])
    print(f"Her gece 03:30'da calisacak. Kayit: {log}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Modeli Mac'te egit, sunucuya gonder")
    p.add_argument("--sunucu", help="sunucu IP adresi")
    p.add_argument("--kullanici", default="root")
    p.add_argument("--uzak", default="/opt/sinyal-ofisi")
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--zamanla", action="store_true", help="her gece otomatik calistir (launchd)")
    p.add_argument("--zamanla-kaldir", action="store_true")
    a = p.parse_args()
    if a.zamanla_kaldir:
        kos(["launchctl", "unload", PLIST], kontrol=False)
        if os.path.exists(PLIST): os.remove(PLIST)
        print("Zamanlama kaldirildi."); sys.exit(0)
    if not a.sunucu: p.error("--sunucu gerekli")
    zamanla(a) if a.zamanla else calistir(a)
