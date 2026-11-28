#!/usr/bin/env python3
"""
Sinyal Ofisi demo trader: 100 $ sahte bakiye, 3x kaldirac, 7/24.
GERCEK ISLEM ACMAZ, API anahtari kullanmaz. Sadece Binance'in herkese acik fiyatlarini okur.
- Her saat: 1 saatlik mumlarla sinyal (bot.py kurallari) + ogrenme (27 ayari son 400 mumda dener)
- Her dakika: anlik fiyatla zarar durdur / kar al kontrolu
- Durumu web/state.json dosyasina yazar; 3B sayfa bunu okur.
"""
import json, os, time, traceback
from datetime import datetime, timezone
import requests
import bot

KOK = os.path.dirname(os.path.abspath(__file__))
HESAP = os.path.join(KOK, "data", "account.json")
DURUM = os.path.join(KOK, "web", "state.json")
LEV, FEE, RISK, BASLANGIC = 3, 0.0005, 0.15, 100.0
GRID = [(al, sat, st) for al in (2, 3, 4) for sat in (-2, -3, -4) for st in (1.5, 2.0, 3.0)]
VARSAYILAN = (3, -2, 2.0)
KISA = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "XRPUSDT": "XRP", "INJUSDT": "INJ", "XAUUSDT": "ALTIN", "XAGUSDT": "GÜMÜŞ"}

def simdi(): return datetime.now(timezone.utc).isoformat(timespec="seconds")

def yaz(yol, veri):
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol + ".tmp", "w", encoding="utf-8") as f: json.dump(veri, f, ensure_ascii=False)
    os.replace(yol + ".tmp", yol)

def hesap_oku():
    try:
        with open(HESAP, encoding="utf-8") as f: return json.load(f)
    except Exception:
        return {"cash": BASLANGIC, "pos": {}, "log": [], "trust": {}, "cool": {}, "gen": 0, "start": simdi(), "equity_hist": []}

def fiyat(sembol, piyasa):
    url = "https://api.binance.com/api/v3/ticker/price" if piyasa == "spot" else "https://fapi.binance.com/fapi/v1/ticker/price"
    r = requests.get(url, params={"symbol": sembol}, timeout=10); r.raise_for_status()
    return float(r.json()["price"])

def pnl(p, px): return p["side"] * (px - p["entry"]) / p["entry"] * p["margin"] * LEV

def ozkaynak(h, fiyatlar):
    return h["cash"] + sum(p["margin"] + pnl(p, fiyatlar.get(s, p["entry"])) for s, p in h["pos"].items())

def kapat(h, s, px, neden):
    p = h["pos"].pop(s); kz = pnl(p, px); ucret = p["margin"] * LEV * FEE
    h["cash"] += p["margin"] + kz - ucret
    net = kz - ucret - p["fee"]; kazandi = net > 0
    h["trust"][s] = min(1.5, max(0.3, h["trust"].get(s, 1.0) * (1.1 if kazandi else 0.85)))
    h["log"].insert(0, {"t": simdi(), "sym": KISA[s], "side": p["side"], "entry": p["entry"], "exit": px, "net": round(net, 4), "why": neden})
    h["log"] = h["log"][:200]
    if neden in ("Zarar durdur", "Kâr al"): h["cool"][s] = time.time() + 3600

def ac(h, s, yon, px, atr, stop_atr, fiyatlar):
    m = min(h["cash"] * 0.98, ozkaynak(h, fiyatlar) * RISK * h["trust"].get(s, 1.0))
    if m < 1: return
    mesafe = min(stop_atr * atr / px, 0.10)
    ucret = m * LEV * FEE; h["cash"] -= m + ucret
    h["pos"][s] = {"side": yon, "entry": px, "margin": m, "fee": ucret, "at": simdi(),
                   "stop": px * (1 - yon * mesafe), "tp": px * (1 + yon * 2 * mesafe)}

def geri_test(d, skor, al, sat, st):
    """Son 400 saatlik mumda 3x, %15 teminat ile basit deneme. Getiri orani doner."""
    c, a = d["close"].values, d["atr"].values; eq, yon, giris, stop, tp = 1.0, 0, 0, 0, 0
    for k in range(max(0, len(c) - 400), len(c)):
        px = c[k]
        if yon and ((yon > 0 and (px <= stop or px >= tp)) or (yon < 0 and (px >= stop or px <= tp))):
            eq *= 1 + LEV * yon * (px - giris) / giris * RISK - 2 * FEE * LEV * RISK; yon = 0
        isaret = 1 if skor[k] >= al else -1 if skor[k] <= sat else 0
        if yon and isaret == -yon:
            eq *= 1 + LEV * yon * (px - giris) / giris * RISK - 2 * FEE * LEV * RISK; yon = 0
        if not yon and isaret:
            yon, giris = isaret, px; m = min(st * a[k] / px, 0.10)
            stop, tp = px * (1 - yon * m), px * (1 + yon * 2 * m)
    return eq - 1

def saatlik(h, fiyatlar, varliklar):
    h["gen"] += 1
    for sembol, ad, piyasa in bot.VARLIKLAR:
        v = varliklar.setdefault(sembol, {"symbol": sembol, "sym": KISA[sembol], "name": ad})
        try:
            df = bot.binance_mum(sembol, piyasa, aralik="1h", limit=700)
            d = bot.gostergeler(df).dropna(subset=["sma200", "rsi", "atr"])
            skorlar, nedenler = [], None
            for _, satir in d.iterrows():
                sg, pu, ne = bot.puanla(satir); skorlar.append(pu); nedenler = ne
            sonuclar = [(geri_test(d, skorlar, *g), g) for g in GRID]
            temel = geri_test(d, skorlar, *VARSAYILAN)
            en_iyi = max(sonuclar, key=lambda x: x[0])
            getiri, (al, sat, st) = en_iyi if en_iyi[0] - temel > 0.002 else (temel, VARSAYILAN)
            son = d.iloc[-1]; puan = skorlar[-1]
            sinyal = "AL" if puan >= al else "SAT" if puan <= sat else "BEKLE"
            v.update({"signal": sinyal, "score": int(puan), "rsi": round(float(son["rsi"]), 1),
                      "atr": float(son["atr"]), "reasons": [n.replace("gunluk", "saatlik").replace("gunlugun", "saatliğin") for n in nedenler],
                      "history": [round(float(x), 6) for x in d["close"].iloc[-48:]],
                      "learn": {"al": al, "sat": sat, "stop_atr": st, "bt": round(getiri * 100, 2)}, "error": None})
            px = fiyatlar.get(sembol, float(son["close"]))
            p = h["pos"].get(sembol)
            if p and ((sinyal == "AL" and p["side"] < 0) or (sinyal == "SAT" and p["side"] > 0)):
                kapat(h, sembol, px, "Ters sinyal")
            if sembol not in h["pos"] and sinyal != "BEKLE" and h["cool"].get(sembol, 0) < time.time():
                ac(h, sembol, 1 if sinyal == "AL" else -1, px, v["atr"], st, fiyatlar)
        except Exception as e:
            v["error"] = str(e)[:200]; traceback.print_exc()

def dakikalik(h, fiyatlar, varliklar):
    for sembol, ad, piyasa in bot.VARLIKLAR:
        try: fiyatlar[sembol] = fiyat(sembol, piyasa)
        except Exception as e: print("fiyat hatasi", sembol, e)
    for s in list(h["pos"]):
        p, px = h["pos"][s], fiyatlar.get(s)
        if px is None: continue
        if (p["side"] > 0 and px <= p["stop"]) or (p["side"] < 0 and px >= p["stop"]): kapat(h, s, px, "Zarar durdur")
        elif (p["side"] > 0 and px >= p["tp"]) or (p["side"] < 0 and px <= p["tp"]): kapat(h, s, px, "Kâr al")

def yayinla(h, fiyatlar, varliklar):
    oz = ozkaynak(h, fiyatlar)
    h["equity_hist"].append([int(time.time()), round(oz, 4)]); h["equity_hist"] = h["equity_hist"][-2000:]
    yaz(HESAP, h)
    pozlar = {KISA[s]: {**p, "pnl": round(pnl(p, fiyatlar.get(s, p["entry"])), 4)} for s, p in h["pos"].items()}
    yaz(DURUM, {"updated_at": simdi(), "leverage": LEV, "start": h["start"], "start_balance": BASLANGIC,
                "equity": round(oz, 4), "cash": round(h["cash"], 4), "gen": h["gen"], "positions": pozlar,
                "log": h["log"][:30], "trust": {KISA[s]: round(t, 2) for s, t in h["trust"].items()},
                "equity_hist": h["equity_hist"][-500:],
                "assets": [{**varliklar.get(s, {"sym": KISA[s], "name": ad}), "price": fiyatlar.get(s)} for s, ad, _ in bot.VARLIKLAR],
                "disclaimer": "Sahte para ile demo. Gerçek işlem açılmaz. Yatırım tavsiyesi değildir."})

def main():
    h, fiyatlar, varliklar, son_saat = hesap_oku(), {}, {}, None
    while True:
        try:
            dakikalik(h, fiyatlar, varliklar)
            saat = datetime.now(timezone.utc).strftime("%Y%m%d%H")
            if saat != son_saat:
                saatlik(h, fiyatlar, varliklar); son_saat = saat
            yayinla(h, fiyatlar, varliklar)
        except Exception:
            traceback.print_exc()
        time.sleep(60)

if __name__ == "__main__":
    main()
