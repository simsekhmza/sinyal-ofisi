#!/usr/bin/env python3
"""
Sinyal Ofisi demo trader v2: uc robot yarisiyor (1x, 3x, 5x), her biri 100 $ SAHTE bakiye.
GERCEK ISLEM ACMAZ, API anahtari kullanmaz. Sadece Binance'in herkese acik fiyatlarini okur.

- Varliklar: ana 6 (BTC, ETH, XRP, INJ, altin, gumus) + piyasa degeri en yuksek 20 coin (gunluk guncellenir).
- Piyasa havasi: ADX(14) > 25 ise TREND, < 20 ise YATAY, arasi KARARSIZ.
  TREND: bot.py puanlamasi (trend takibi). YATAY: Bollinger + RSI ile ortalamaya donus.
  KARARSIZ: trend puanlamasi ama esik bir puan daha siki.
- Her saat: 1 saatlik mumlarla sinyal + ogrenme (27 ayari son 400 mumda dener).
- Her dakika: anlik fiyatla zarar durdur / kar al kontrolu, karne guncellemesi.
- Durumu web/state.json dosyasina yazar; 3B sayfa bunu okur.
"""
import json, os, threading, time, traceback
from datetime import datetime, timezone
import numpy as np
import requests
import bot
import ml
import haber

KOK = os.path.dirname(os.path.abspath(__file__))
ESKI_HESAP = os.path.join(KOK, "data", "account.json")
HESAPLAR = os.path.join(KOK, "data", "accounts.json")
DURUM = os.path.join(KOK, "web", "state.json")
FEE, RISK, BASLANGIC = 0.0005, 0.08, 100.0
ROBOTLAR = [("temkinli", "Temkinli", 1), ("dengeli", "Dengeli", 3), ("agresif", "Agresif", 5)]
GRID = [(al, sat, st) for al in (2, 3, 4) for sat in (-2, -3, -4) for st in (1.5, 2.0, 3.0)]
VARSAYILAN = (3, -2, 2.0)
KISA = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "XRPUSDT": "XRP", "INJUSDT": "INJ", "XAUUSDT": "ALTIN", "XAGUSDT": "GÜMÜŞ"}
EK_SAYI = 20
# Piyasa degeri listesinde olup ayri islem gormeye degmeyenler: stablecoin, sarili/stake edilmis kopyalar, altin tokenlari
HARIC = set("""usdt usdc usds usde dai fdusd tusd pyusd usd1 busd usdd rlusd frax gho usdg usd0 eurc usdtb usyc buidl susds susde
bfusd usdf usdx lusd crvusd figr_heloc wbtc weth steth wsteth weeth cbbtc wbeth reth bnsol jitosol lbtc solvbtc meth ezeth rseth
clbtc msol bbsol paxg xaut""".split())
YEDEK = ["BNB", "SOL", "TRX", "DOGE", "ADA", "LINK", "XLM", "BCH", "SUI", "AVAX", "HBAR", "LTC", "TON", "SHIB", "DOT",
         "UNI", "NEAR", "AAVE", "PEPE", "APT", "ICP", "ETC", "ZEC", "HYPE"]


def kisa(s): return KISA.get(s, s[:-4] if s.endswith("USDT") else s)


def spot_semboller():
    r = requests.get("https://api.binance.com/api/v3/ticker/price", timeout=15); r.raise_for_status()
    return {x["symbol"]: float(x["price"]) for x in r.json()}


def ek_listeyi_guncelle(k):
    """Gunde bir kez: CoinGecko'da piyasa degeri en yuksek, Binance'te USDT cifti olan 20 coin (ana 6 haric)."""
    ek = k.get("extras") or {}
    if ek.get("list") and time.time() - ek.get("t", 0) < 86400: return
    ana = {s for s, _, _ in bot.VARLIKLAR}
    try:
        binance = spot_semboller()
    except Exception as e:
        print("binance sembol listesi alinamadi", e); return
    secilen = []
    try:
        r = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                         params={"vs_currency": "usd", "order": "market_cap_desc", "per_page": 120, "page": 1}, timeout=20)
        r.raise_for_status()
        for c in r.json():
            sym = (c.get("symbol") or "").lower()
            if sym in HARIC or ("usd" in sym and 0.97 < (c.get("current_price") or 0) < 1.03): continue
            bs = sym.upper() + "USDT"
            if bs in binance and bs not in ana and bs not in [x[0] for x in secilen]:
                secilen.append([bs, c.get("name") or sym.upper(), c.get("market_cap_rank")])
            if len(secilen) >= EK_SAYI: break
        kaynak = "coingecko"
    except Exception as e:
        print("coingecko alinamadi, yedek liste", e)
        secilen = [[x + "USDT", x, None] for x in YEDEK if x + "USDT" in binance][:EK_SAYI]
        kaynak = "yedek"
    if secilen:
        k["extras"] = {"t": time.time(), "list": secilen, "source": kaynak}


def varliklar(k):
    return list(bot.VARLIKLAR) + [(s, ad, "spot") for s, ad, _ in (k.get("extras") or {}).get("list", [])]


def simdi(): return datetime.now(timezone.utc).isoformat(timespec="seconds")


def yaz(yol, veri):
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol + ".tmp", "w", encoding="utf-8") as f: json.dump(veri, f, ensure_ascii=False)
    os.replace(yol + ".tmp", yol)


def bos_hesap(): return {"cash": BASLANGIC, "pos": {}, "log": [], "trust": {}, "cool": {}, "peak": BASLANGIC, "maxdd": 0.0}


def hesaplari_oku():
    try:
        with open(HESAPLAR, encoding="utf-8") as f: return json.load(f)
    except Exception:
        pass
    k = {"start": simdi(), "gen": 0, "btc_start": None, "hist": [], "robots": {r: bos_hesap() for r, _, _ in ROBOTLAR}}
    try:  # v1'deki tek hesabi "dengeli" robota tasi
        with open(ESKI_HESAP, encoding="utf-8") as f: eski = json.load(f)
        d = k["robots"]["dengeli"]
        for a in ("cash", "pos", "log", "trust", "cool"): d[a] = eski.get(a, d[a])
        k["gen"] = eski.get("gen", 0)
    except Exception:
        pass
    return k


def fiyat(sembol, piyasa):
    url = "https://api.binance.com/api/v3/ticker/price" if piyasa == "spot" else "https://fapi.binance.com/fapi/v1/ticker/price"
    r = requests.get(url, params={"symbol": sembol}, timeout=10); r.raise_for_status()
    return float(r.json()["price"])


def pnl(p, px, lev): return p["side"] * (px - p["entry"]) / p["entry"] * p["margin"] * lev


def ozkaynak(h, fiyatlar, lev):
    return h["cash"] + sum(p["margin"] + pnl(p, fiyatlar.get(s, p["entry"]), lev) for s, p in h["pos"].items())


def kapat(h, s, px, neden, lev):
    p = h["pos"].pop(s); kz = pnl(p, px, lev); ucret = p["margin"] * lev * FEE
    h["cash"] += max(0.0, p["margin"] + kz) - ucret   # tasfiye: teminattan fazlasi kaybedilmez
    net = max(-p["margin"], kz) - ucret - p["fee"]; kazandi = net > 0
    h["trust"][s] = min(1.5, max(0.3, h["trust"].get(s, 1.0) * (1.1 if kazandi else 0.85)))
    h["log"].insert(0, {"t": simdi(), "sym": kisa(s), "side": p["side"], "entry": p["entry"], "exit": px,
                        "net": round(net, 4), "why": neden, "mode": p.get("mode", "")})
    h["log"] = h["log"][:300]
    if neden in ("Zarar durdur", "Kâr al", "Tasfiye"): h["cool"][s] = time.time() + 3600


def ac(h, s, yon, px, mesafe, tp_kat, mod, lev, fiyatlar, kat=1.0):
    m = min(h["cash"] * 0.98, ozkaynak(h, fiyatlar, lev) * RISK * h["trust"].get(s, 1.0) * kat)
    if m < 1: return
    ucret = m * lev * FEE; h["cash"] -= m + ucret
    h["pos"][s] = {"side": yon, "entry": px, "margin": m, "fee": ucret, "at": simdi(), "mode": mod,
                   "stop": px * (1 - yon * mesafe), "tp": px * (1 + yon * tp_kat * mesafe)}


# ---------------------------------------------------------------- piyasa havasi
adx = ml.adx


def rejim(a): return "TREND" if a > 25 else "YATAY" if a < 20 else "KARARSIZ"


def yatay_isaret(satir):
    """Yatay piyasada ortalamaya donus: alt bant + dusuk RSI -> AL, ust bant + yuksek RSI -> SAT."""
    c, r = satir["close"], satir["rsi"]
    if c <= satir["bb_alt"] and r < 35: return 1, f"Yatay piyasa: fiyat alt bantta ve RSI {r:.0f}, ortalamaya dönüş bekleniyor"
    if c >= satir["bb_ust"] and r > 65: return -1, f"Yatay piyasa: fiyat üst bantta ve RSI {r:.0f}, geri çekilme bekleniyor"
    return 0, f"Yatay piyasa: fiyat bantların içinde (RSI {r:.0f}), uç noktayı bekliyor"


def isaret(k, al, sat, skor, rej, yat):
    if rej[k] == "YATAY": return yat[k]
    if rej[k] == "KARARSIZ": al, sat = al + 1, sat - 1
    return 1 if skor[k] >= al else -1 if skor[k] <= sat else 0


def geri_test(d, skor, rej, yat, al, sat, st, lev=3):
    c, a = d["close"].values, d["atr"].values; eq, yon, giris, stop, tp = 1.0, 0, 0, 0, 0
    for k in range(max(0, len(c) - 400), len(c)):
        px = c[k]
        if yon and ((yon > 0 and (px <= stop or px >= tp)) or (yon < 0 and (px >= stop or px <= tp))):
            eq *= 1 + lev * yon * (px - giris) / giris * RISK - 2 * FEE * lev * RISK; yon = 0
        i = isaret(k, al, sat, skor, rej, yat)
        if yon and i == -yon:
            eq *= 1 + lev * yon * (px - giris) / giris * RISK - 2 * FEE * lev * RISK; yon = 0
        if not yon and i:
            yon, giris = i, px; m = min(st * a[k] / px, 0.10); kat = 1 if rej[k] == "YATAY" else 2
            stop, tp = px * (1 - yon * m), px * (1 + yon * kat * m)
    return eq - 1


# ---------------------------------------------------------------- ders defteri
def ders_gecmis(d, skor, rej, yat, al, sat, st):
    """Son 600 saatte kurallarla acilacak islemleri simule eder; her (hava, yon) kurulumu icin sonuc tutar."""
    c, a = d["close"].values, d["atr"].values; yon, giris, stop, tp, mod = 0, 0, 0, 0, ""; out = {}
    def yaz_(px):
        r = yon * (px - giris) / giris; key = f"{mod}_{'L' if yon > 0 else 'S'}"
        x = out.setdefault(key, {"n": 0, "w": 0, "r": 0.0}); x["n"] += 1; x["w"] += int(r > 0.001); x["r"] += r
    for k in range(max(0, len(c) - 600), len(c)):
        px = c[k]
        if yon and ((yon > 0 and (px <= stop or px >= tp)) or (yon < 0 and (px >= stop or px <= tp))): yaz_(px); yon = 0
        i = isaret(k, al, sat, skor, rej, yat)
        if yon and i == -yon: yaz_(px); yon = 0
        if not yon and i:
            yon, giris, mod = i, px, rej[k]; m = min(st * a[k] / px, 0.10); kat = 1 if rej[k] == "YATAY" else 2
            stop, tp = px * (1 - yon * m), px * (1 + yon * kat * m)
    return out


def ders_canli(k, sym):
    out = {}
    for x in k["robots"]["dengeli"]["log"]:
        if x.get("sym") != sym or not x.get("mode"): continue
        key = f"{x['mode']}_{'L' if x['side'] > 0 else 'S'}"
        r = x["net"]; o = out.setdefault(key, {"n": 0, "w": 0, "r": 0.0}); o["n"] += 1; o["w"] += int(r > 0); o["r"] += r
    return out


HAVA = {"TREND": "trendde", "YATAY": "yatayda", "KARARSIZ": "kararsız havada"}


def ders_metni(key, n, w):
    mod, y = key.split("_"); return f"{HAVA.get(mod, mod)} {'long' if y == 'L' else 'short'}: {n} işlemden {w} kazanç"


def ders_karar(gecmis, canli, mod, yon):
    """Canli islemler 2 kat agirlikli. Cok kotu kurulumu engeller, iyi kurulumda teminati artirir."""
    key = f"{mod}_{'L' if yon > 0 else 'S'}"
    g, c = gecmis.get(key, {}), canli.get(key, {})
    n = g.get("n", 0) + 2 * c.get("n", 0); w = g.get("w", 0) + 2 * c.get("w", 0)
    if n < 6: return 1.0, None
    oran = w / n
    if oran < 0.35: return 0.0, f"Ders: bu coinde {ders_metni(key, g.get('n',0)+c.get('n',0), g.get('w',0)+c.get('w',0))}, bu kurulum atlandı"
    if oran > 0.6: return 1.3, f"Ders: bu coinde {ders_metni(key, g.get('n',0)+c.get('n',0), g.get('w',0)+c.get('w',0))}, teminat artırıldı"
    return 1.0, None


TAHMINCI = ml.Tahminci()
EMIR = ml.EmirKaydi()


def saatlik(k, fiyatlar, vdict):
    k["gen"] += 1
    ek_listeyi_guncelle(k)
    ana = {s for s, _, _ in bot.VARLIKLAR}
    TAHMINCI.yukle(); btc_r24 = None
    ml_taze = TAHMINCI.yas_saat() is not None and TAHMINCI.yas_saat() < 72
    k.setdefault("ders", {})
    try: k["nabiz"] = haber.nabiz([kisa(s) for s, _, _ in varliklar(k)])
    except Exception: traceback.print_exc()
    nb = k.get("nabiz")
    for sembol, ad, piyasa in varliklar(k):
        v = vdict.setdefault(sembol, {"symbol": sembol, "sym": kisa(sembol), "name": ad})
        v["group"] = "ana" if sembol in ana else "ek"
        try:
            df = ml.canli_mum(sembol, piyasa, limit=700)
            if sembol == "BTCUSDT": btc_r24 = df["close"].pct_change(24)
            d = bot.gostergeler(df)
            d["adx"] = adx(d)
            d = d.dropna(subset=["sma200", "rsi", "atr", "adx", "bb_alt"])
            skor, rej, yat, nedenler = [], [], [], None
            for _, satir in d.iterrows():
                _, pu, ne = bot.puanla(satir); skor.append(pu); nedenler = ne
                rej.append(rejim(satir["adx"])); yat.append(yatay_isaret(satir)[0])
            temel = geri_test(d, skor, rej, yat, *VARSAYILAN)
            en_iyi = max(((geri_test(d, skor, rej, yat, *g), g) for g in GRID), key=lambda x: x[0])
            getiri, (al, sat, st) = en_iyi if en_iyi[0] - temel > 0.002 else (temel, VARSAYILAN)
            son = d.iloc[-1]; n = len(d) - 1
            i = isaret(n, al, sat, skor, rej, yat); sinyal = "AL" if i > 0 else "SAT" if i < 0 else "BEKLE"
            mod = rej[n]
            if mod == "YATAY":
                gerekce = [yatay_isaret(son)[1]]
            else:
                gerekce = [x.replace("gunluk", "saatlik").replace("gunlugun", "saatliğin") for x in nedenler]
                if mod == "KARARSIZ": gerekce.append("Piyasa kararsız: işlem için bir puan daha güçlü sinyal gerekiyor")
            kural = i
            # makine ogrenmesi: model bu coinde testte tuttuysa kurallari onaylar, reddeder ya da tek basina karar verir
            p_up, ml_aktif = None, False
            try:
                p_up = TAHMINCI.olasilik(sembol, df, btc_r24, ml.canli_funding(sembol))
                ml_aktif = p_up is not None and ml_taze and TAHMINCI.coin_kullan(sembol)
            except Exception as e:
                print("ml tahmin hatasi", sembol, e)
            if ml_aktif:
                yuzde = round(p_up * 100)
                if i == 1 and p_up < 0.45: i = 0; gerekce.append(f"Model kurala katılmıyor: 4 saatte yükseliş olasılığı %{yuzde}, alım iptal")
                elif i == -1 and p_up > 0.55: i = 0; gerekce.append(f"Model kurala katılmıyor: 4 saatte yükseliş olasılığı %{yuzde}, satış iptal")
                elif i == 0 and p_up >= 0.62: i = 1; gerekce.append(f"Model güçlü yükseliş bekliyor: olasılık %{yuzde}")
                elif i == 0 and p_up <= 0.38: i = -1; gerekce.append(f"Model güçlü düşüş bekliyor: yükseliş olasılığı %{yuzde}")
                else: gerekce.append(f"Model: 4 saatte yükseliş olasılığı %{yuzde}")
            elif p_up is not None:
                gerekce.append(f"Model bu coinde testte tutmadı, sadece kurallar kullanılıyor (olasılık %{round(p_up * 100)})")
            # ders defteri
            gecmis = ders_gecmis(d, skor, rej, yat, al, sat, st); canli = ders_canli(k, kisa(sembol))
            kat = 1.0
            if i:
                kat, ders_notu = ders_karar(gecmis, canli, mod, i)
                if ders_notu: gerekce.append(ders_notu)
                if kat == 0: i = 0
            if i:
                izin, haber_notu = haber.haber_karari(nb, kisa(sembol), i)
                if haber_notu: gerekce.append(haber_notu)
                if not izin: i = 0
            birlesik = {}
            for kaynak, carpan in ((gecmis, 1), (canli, 2)):
                for key, x in kaynak.items():
                    b = birlesik.setdefault(key, {"n": 0, "w": 0, "nc": 0}); b["n"] += x["n"]; b["w"] += x["w"]
                    if carpan == 2: b["nc"] += x["n"]
            k["ders"][kisa(sembol)] = birlesik
            sinyal = "AL" if i > 0 else "SAT" if i < 0 else "BEKLE"
            v.update({"signal": sinyal, "rule": kural, "p_up": None if p_up is None else round(p_up, 3), "ml_on": ml_aktif,
                      "lessons": birlesik, "score": int(skor[n]), "rsi": round(float(son["rsi"]), 1),
                      "adx": round(float(son["adx"]), 1), "regime": mod, "atr": float(son["atr"]), "reasons": gerekce,
                      "history": [round(float(x), 6) for x in d["close"].iloc[-48:]],
                      "learn": {"al": al, "sat": sat, "stop_atr": st, "bt": round(getiri * 100, 2)}, "error": None})
            px = fiyatlar.get(sembol, float(son["close"]))
            mesafe = min(st * v["atr"] / px, 0.10); tp_kat = 1 if mod == "YATAY" else 2
            for rid, _, lev in ROBOTLAR:
                h = k["robots"][rid]; p = h["pos"].get(sembol)
                if p and ((sinyal == "AL" and p["side"] < 0) or (sinyal == "SAT" and p["side"] > 0)):
                    kapat(h, sembol, px, "Ters sinyal", lev)
                if sembol not in h["pos"] and sinyal != "BEKLE" and h["cool"].get(sembol, 0) < time.time():
                    ac(h, sembol, i, px, mesafe, tp_kat, mod, lev, fiyatlar, kat)
        except Exception as e:
            v["error"] = str(e)[:200]; traceback.print_exc()


def dakikalik(k, fiyatlar):
    try:
        hepsi = spot_semboller()
        istenen = {s for s, _, p in varliklar(k) if p == "spot"} | {s for r in k["robots"].values() for s in r["pos"]}
        fiyatlar.update({s: hepsi[s] for s in istenen if s in hepsi})
    except Exception as e: print("spot fiyat hatasi", e)
    for sembol, ad, piyasa in bot.VARLIKLAR:
        if piyasa == "spot": continue
        try: fiyatlar[sembol] = fiyat(sembol, piyasa)
        except Exception as e: print("fiyat hatasi", sembol, e)
    # emir defteri: her dakika olc, saatlik ortalamayi kaydet (ileride modele girer)
    for sembol, ad, piyasa in varliklar(k):
        try:
            o = ml.emir_defteri(sembol, piyasa)
            if o: EMIR.ekle(sembol, o)
        except Exception as e: print("emir defteri hatasi", sembol, e)
    for rid, _, lev in ROBOTLAR:
        h = k["robots"][rid]
        for s in list(h["pos"]):
            p, px = h["pos"][s], fiyatlar.get(s)
            if px is None: continue
            hareket = p["side"] * (px - p["entry"]) / p["entry"]
            if hareket <= -1 / lev * 0.9: kapat(h, s, px, "Tasfiye", lev)
            elif (p["side"] > 0 and px <= p["stop"]) or (p["side"] < 0 and px >= p["stop"]): kapat(h, s, px, "Zarar durdur", lev)
            elif (p["side"] > 0 and px >= p["tp"]) or (p["side"] < 0 and px <= p["tp"]): kapat(h, s, px, "Kâr al", lev)


def seyrelt(hist, azami=3000):
    """Bakiye gecmisi buyudukce eski yarisini seyreltir (son gunler ayrintili kalir)."""
    if len(hist) > azami:
        yari = len(hist) // 2
        hist[:] = hist[:yari:2] + hist[yari:]


def karne(h, oz):
    kapanan = h["log"]; kaz = sum(1 for x in kapanan if x["net"] > 0)
    return {"equity": round(oz, 4), "ret": round((oz / BASLANGIC - 1) * 100, 2), "maxdd": round(h["maxdd"], 2),
            "trades": len(kapanan), "winrate": round(kaz / len(kapanan) * 100, 1) if kapanan else None,
            "best": max((x["net"] for x in kapanan), default=None), "worst": min((x["net"] for x in kapanan), default=None)}


def yayinla(k, fiyatlar, vdict):
    btc = fiyatlar.get("BTCUSDT")
    if btc and not k.get("btc_start"): k["btc_start"] = btc
    satir = [int(time.time())]; robotlar = []
    for rid, ad, lev in ROBOTLAR:
        h = k["robots"][rid]; oz = ozkaynak(h, fiyatlar, lev)
        h["peak"] = max(h.get("peak", BASLANGIC), oz)
        h["maxdd"] = max(h.get("maxdd", 0.0), (1 - oz / h["peak"]) * 100)
        satir.append(round(oz, 3))
        robotlar.append({"id": rid, "name": ad, "lev": lev, "cash": round(h["cash"], 4), "stats": karne(h, oz),
                         "positions": {kisa(s): {**p, "pnl": round(pnl(p, fiyatlar.get(s, p["entry"]), lev), 4)} for s, p in h["pos"].items()},
                         "log": h["log"][:25], "trust": {kisa(s): round(t, 2) for s, t in h["trust"].items()}})
    tut = round(BASLANGIC * btc / k["btc_start"], 3) if btc and k.get("btc_start") else None
    satir.append(tut)
    son = k["hist"][-1][0] if k["hist"] else 0
    if satir[0] - son >= 300: k["hist"].append(satir); seyrelt(k["hist"])   # 5 dakikada bir nokta
    yaz(HESAPLAR, k)
    lider = max(robotlar, key=lambda r: r["stats"]["equity"])["id"]
    yaz(DURUM, {"version": 2, "updated_at": simdi(), "start": k["start"], "start_balance": BASLANGIC, "gen": k["gen"],
                "robots": robotlar, "leader": lider,
                "bench": {"name": "BTC al-tut", "btc_start": k.get("btc_start"), "btc_now": btc, "equity": tut},
                "hist_cols": ["t"] + [r for r, _, _ in ROBOTLAR] + ["btc"], "hist": k["hist"] + [satir],
                "assets": [{**vdict.get(s, {"sym": kisa(s), "name": ad}), "price": fiyatlar.get(s), "ob": EMIR.son.get(s), "group": "ana" if i < len(bot.VARLIKLAR) else "ek",
                            "rank": (None if i < len(bot.VARLIKLAR) else k["extras"]["list"][i - len(bot.VARLIKLAR)][2])}
                           for i, (s, ad, _) in enumerate(varliklar(k))],
                "extras_source": (k.get("extras") or {}).get("source"),
                "model": TAHMINCI.meta,
                "pulse": k.get("nabiz"),
                "disclaimer": "Sahte para ile demo. Gerçek işlem açılmaz. Yatırım tavsiyesi değildir."})


MAC_BEKLEME_SAAT = 48     # Mac'ten bu kadar saat yeni model gelmezse sunucu yine kendisi egitir
EGITIM = {"is": None}


def _egitim_isi(liste):
    try:
        try: os.nice(10)      # egitim robotun dakikalik islerini yavaslatmasin
        except Exception: pass
        ml.egit(liste)
    except Exception:
        traceback.print_exc()


def egitim_gerekli():
    yas = TAHMINCI.yas_saat()
    if yas is None or "ozler" not in (TAHMINCI.meta or {}): return True
    if TAHMINCI.kaynak() == "mac": return yas >= MAC_BEKLEME_SAAT   # Mac egitiyor, sunucu bekler
    return yas >= 24


def egitimi_baslat(k):
    """Egitim ayri bir is parcaciginda calisir; robot bu sirada stop / kar al kontrolune devam eder."""
    if EGITIM["is"] is not None and EGITIM["is"].is_alive(): return
    ek_listeyi_guncelle(k)
    EGITIM["is"] = threading.Thread(target=_egitim_isi, args=(list(varliklar(k)),), daemon=True, name="egitim")
    EGITIM["is"].start()


def main():
    k, fiyatlar, vdict, son_saat = hesaplari_oku(), {}, {}, None
    TAHMINCI.yukle(); son_egitim_denemesi = 0
    while True:
        try:
            dakikalik(k, fiyatlar)
            TAHMINCI.yukle()   # Mac'ten ya da arka plandaki egitimden yeni model geldiyse al
            # model gunde bir yeniden egitilir (Mac egitiyorsa sunucu bekler); basarisizsa bir saat sonra tekrar
            if egitim_gerekli() and time.time() - son_egitim_denemesi > 3600:
                son_egitim_denemesi = time.time()
                try: egitimi_baslat(k)
                except Exception: traceback.print_exc()
            saat = datetime.now(timezone.utc).strftime("%Y%m%d%H")
            if saat != son_saat:
                saatlik(k, fiyatlar, vdict); son_saat = saat
            yayinla(k, fiyatlar, vdict)
        except Exception:
            traceback.print_exc()
        time.sleep(60)


if __name__ == "__main__":
    main()
