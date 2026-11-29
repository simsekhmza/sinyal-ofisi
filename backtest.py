#!/usr/bin/env python3
"""
Sinyal Ofisi backtest (olay tabanli, sahte para).  Mac'te calistirmak icin tasarlandi.

Canli robotla AYNI kurallari (bot.puanla + demo.py'deki piyasa havasi / yatay strateji) gecmis veride calistirir,
ama canli robottan daha gercekci olcer:
  - Varsayilan 15 dakikalik mum. 1 saatlik ve 4 saatlik de olur.
  - Stop ve kar al seviyeleri mumun ICINDEKI en yuksek / en dusuk fiyatla kontrol edilir.
    Ayni mumda ikisine de degdiyse once stop'a degdigi varsayilir (temkinli taraf).
    Fiyat stop'un otesinde acildiysa (bosluk) cikis acilis fiyatindan olur.
  - Her alim-satimda ucret (%0,05) ve kayma (varsayilan %0,02) dusulur.
  - 26 varlik tek bir kasayi paylasir; teminat, kaldirac ve tasfiye canli robottaki gibidir.
  - Sonuc BTC al-tut ile ayni donemde kiyaslanir. Sharpe, en buyuk dusus, islem sayisi, kazanma orani,
    kar faktoru, hava/yon kirilimi (ders defterinin buyuk orneklemli hali) raporlanir.

Ayar secimi:
  --mod sabit     : her coinde varsayilan esikler (AL 3, SAT -2, stop 2 ATR)
  --mod haftalik  : walk-forward. Her hafta, sadece GECMIS --pencere gunune bakarak 27 ayardan en iyisi secilir
                    ve sonraki hafta o ayarla islem yapilir. Gelecek veri asla kullanilmaz.

Kapsam disi (bilerek): makine ogrenmesi filtresi, ders defteri, trust carpani, haber filtresi, funding maliyeti.
Once kurallarin kendisinin para kazandirip kazandirmadigini olcmek icin.

Ornekler:
    python backtest.py                                  # 15m, son 180 gun, 26 varlik, 1x/3x/5x
    python backtest.py --gun 365 --ust-filtre           # 1 saatlik trend yonunde islem
    python backtest.py --mod haftalik --gun 120
    python backtest.py --varliklar BTC,ETH,SOL --aralik 1h
    python backtest.py --sunucu http://SUNUCU:8090      # varlik listesini canli robottan al
"""
import argparse, json, os, sys, time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

import bot
import ml
import demo

KOK = os.path.dirname(os.path.abspath(__file__))
VERI = os.path.join(KOK, "data", "mumlar_bt")
RAPOR = os.path.join(KOK, "data", "backtest")
DAKIKA = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}
FEE, RISK, BASLANGIC = demo.FEE, demo.RISK, demo.BASLANGIC
GRID, VARSAYILAN = demo.GRID, demo.VARSAYILAN
HAVA_KOD = {0: "YATAY", 1: "KARARSIZ", 2: "TREND"}


# ============================================================================ veri
def _indir(url, sembol, aralik, bas_ms, bitis_ms=None, lim=1000):
    satirlar = []
    while True:
        p = {"symbol": sembol, "interval": aralik, "limit": lim, "startTime": int(bas_ms)}
        if bitis_ms: p["endTime"] = int(bitis_ms)
        parca = ml._istek(url, p)
        if not parca: break
        satirlar += parca; bas_ms = parca[-1][0] + 1
        if len(parca) < lim or (bitis_ms and bas_ms >= bitis_ms): break
        time.sleep(0.15)
    return satirlar


def gecmis(sembol, piyasa, aralik, gun, klasor=VERI, cevrimdisi=False):
    """Binance'ten gecmis mum. Diskte onbellek tutar; tekrar calistirinca sadece eksik kisim iner."""
    yol = os.path.join(klasor, f"{sembol}_{aralik}.pkl")
    try: eski = pd.read_pickle(yol)
    except Exception: eski = None
    if cevrimdisi:
        if eski is None: raise FileNotFoundError(f"{yol} yok (cevrimdisi mod)")
        return eski
    url = bot.SPOT_URL if piyasa == "spot" else bot.FUT_URL
    lim = 1000 if piyasa == "spot" else 1500
    adim = DAKIKA[aralik] * 60000
    hedef = int(time.time() * 1000) - gun * 86400000
    parcalar = []
    if eski is None or not len(eski):
        parcalar.append(ml._df(_indir(url, sembol, aralik, hedef, lim=lim)))
    else:
        ilk = int(eski.index[0].timestamp() * 1000); son = int(eski.index[-1].timestamp() * 1000)
        if ilk - hedef > adim:
            geri = _indir(url, sembol, aralik, hedef, ilk - 1, lim=lim)
            if geri: parcalar.append(ml._df(geri))
        parcalar.append(eski)
        ileri = _indir(url, sembol, aralik, son + 1, lim=lim)
        if ileri: parcalar.append(ml._df(ileri))
    df = pd.concat([p for p in parcalar if p is not None and len(p)])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    os.makedirs(klasor, exist_ok=True)
    df.to_pickle(yol + ".tmp"); os.replace(yol + ".tmp", yol)
    return df


def varlik_listesi(secim=None, sunucu=None):
    """Ana 6 + piyasa degeri en yuksek 20. Once canli robotun listesi (sunucu ya da data/accounts.json), yoksa yedek liste."""
    ana = list(bot.VARLIKLAR); ek = []
    if sunucu:
        import requests
        j = requests.get(sunucu.rstrip("/") + "/state.json", timeout=20).json()
        anaset = {s for s, _, _ in ana}
        ek = [(a["symbol"], a.get("name", a["symbol"]), "spot") for a in j.get("assets", [])
              if a.get("symbol") and a["symbol"] not in anaset]
    else:
        try:
            with open(demo.HESAPLAR, encoding="utf-8") as f:
                ek = [(s, ad, "spot") for s, ad, _ in json.load(f).get("extras", {}).get("list", [])]
        except Exception:
            ek = [(x + "USDT", x, "spot") for x in demo.YEDEK[:demo.EK_SAYI]]
    hepsi = ana + ek
    if secim:
        isim = {x.strip().upper() for x in secim.split(",")}
        hepsi = [v for v in hepsi if demo.kisa(v[0]).upper() in isim or v[0] in isim]
    return hepsi


# ============================================================================ sinyaller
def puan_vektor(d):
    """bot.puanla'nin vektor hali (her mum icin ayni puani verir, testte birebir karsilastirildi)."""
    c, s50, s200 = d["close"].values, d["sma50"].values, d["sma200"].values
    puan = np.where((c > s200) & (s50 > s200), 2, np.where((c < s200) & (s50 < s200), -2, 0))
    puan = puan + np.where(d["macd_hist"].values > 0, 1, -1)
    r = d["rsi"].values
    puan = puan + np.where(r < 30, 1, np.where(r > 70, -1, 0))
    puan = puan + np.where(c < d["bb_alt"].values, 1, np.where(c > d["bb_ust"].values, -1, 0))
    h = d["hacim_orani"].values; o = d["open"].values
    yuksek = ~np.isnan(h) & (h > 1.5)
    puan = puan + np.where(yuksek & (c > o), 1, np.where(yuksek & (c < o), -1, 0))
    return puan.astype(int)


def hazirla(df, aralik, ust_filtre=False):
    """Gostergeler, puan, piyasa havasi, yatay isareti. Isteğe bagli 1 saatlik trend yonu (bakmadan once kapanmis mumla)."""
    d = bot.gostergeler(df)
    d["adx"] = ml.adx(d)
    d = d.dropna(subset=["sma200", "rsi", "atr", "adx", "bb_alt"]).copy()
    d["skor"] = puan_vektor(d)
    a = d["adx"].values
    d["hava"] = np.where(a > 25, 2, np.where(a < 20, 0, 1))          # 2 trend, 0 yatay, 1 kararsiz
    c, r = d["close"].values, d["rsi"].values
    d["yat"] = np.where((c <= d["bb_alt"].values) & (r < 35), 1, np.where((c >= d["bb_ust"].values) & (r > 65), -1, 0))
    d["ust"] = 0
    if ust_filtre and DAKIKA[aralik] < 60:
        s = df.resample("1h", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        u = bot.gostergeler(s)
        yon = np.where((u["close"] > u["sma200"]) & (u["sma50"] > u["sma200"]), 1,
                       np.where((u["close"] < u["sma200"]) & (u["sma50"] < u["sma200"]), -1, 0))
        yon = pd.Series(yon, index=u.index + pd.Timedelta(hours=1))   # 1 saatlik mum ancak kapaninca bilinir
        kapanis = d.index + pd.Timedelta(minutes=DAKIKA[aralik])
        d["ust"] = yon.reindex(yon.index.union(kapanis)).ffill().reindex(kapanis).fillna(0).astype(int).values
    return d


def yon_dizisi(skor, hava, yat, al, sat, ust=None):
    """demo.isaret'in vektor hali. ust: 1 saatlik trend (+1 sadece long, -1 sadece short, 0 serbest)."""
    al_ = np.where(hava == 1, al + 1, al); sat_ = np.where(hava == 1, sat - 1, sat)
    y = np.where(hava == 0, yat, np.where(skor >= al_, 1, np.where(skor <= sat_, -1, 0)))
    if ust is not None:
        y = np.where((ust == 1) & (y < 0), 0, np.where((ust == -1) & (y > 0), 0, y))
    return y.astype(int)


# ============================================================================ tek coin hizli simulasyon (ayar secimi icin)
def tek_sim(o, h, l, c, atr, yon, hava, st, lev=3, kayma=0.0002):
    """Sabit teminatla tek coin, mum ici stop/kar al. Ayar karsilastirmak icin getiri (oran) dondurur."""
    eq = 1.0; poz = 0; giris = stop = tp = 0.0; maliyet = (2 * FEE + 2 * kayma) * lev * RISK
    for k in range(len(c)):
        if poz:
            if poz > 0:
                if l[k] <= stop: px = min(o[k], stop)
                elif h[k] >= tp: px = max(o[k], tp)
                else: px = 0.0
            else:
                if h[k] >= stop: px = max(o[k], stop)
                elif l[k] <= tp: px = min(o[k], tp)
                else: px = 0.0
            if px:
                eq *= 1 + max(-1.0, lev * poz * (px - giris) / giris) * RISK - maliyet; poz = 0
        y = yon[k]
        if poz and y == -poz:
            eq *= 1 + max(-1.0, lev * poz * (c[k] - giris) / giris) * RISK - maliyet; poz = 0
        if not poz and y:
            poz, giris = y, c[k]; m = min(st * atr[k] / c[k], 0.10); kat = 1 if hava[k] == 0 else 2
            stop, tp = giris * (1 - poz * m), giris * (1 + poz * kat * m)
    return eq - 1


def haftalik_ayarlar(d, pencere_gun, aralik, ust_filtre, kayma, log):
    """Her hafta basinda, sadece gecmis pencere_gun'e bakarak en iyi (al, sat, stop) ayarini secer."""
    bar_gun = 1440 // DAKIKA[aralik]; pencere = pencere_gun * bar_gun; hafta = 7 * bar_gun
    o, h, l, c, a = (d[x].values for x in ("open", "high", "low", "close", "atr"))
    sk, hv, yt = d["skor"].values, d["hava"].values, d["yat"].values; ust = d["ust"].values if ust_filtre else None
    yonler = {(al, sat): yon_dizisi(sk, hv, yt, al, sat, ust) for al in (2, 3, 4) for sat in (-2, -3, -4)}
    al_d = np.full(len(d), VARSAYILAN[0]); sat_d = np.full(len(d), VARSAYILAN[1]); st_d = np.full(len(d), VARSAYILAN[2])
    for bas in range(pencere, len(d), hafta):
        g = slice(bas - pencere, bas)
        temel = tek_sim(o[g], h[g], l[g], c[g], a[g], yonler[VARSAYILAN[:2]][g], hv[g], VARSAYILAN[2], kayma=kayma)
        en_iyi, ayar = temel, VARSAYILAN
        for al, sat, st in GRID:
            r = tek_sim(o[g], h[g], l[g], c[g], a[g], yonler[(al, sat)][g], hv[g], st, kayma=kayma)
            if r > en_iyi + 0.002: en_iyi, ayar = r, (al, sat, st)
        son = min(bas + hafta, len(d))
        al_d[bas:son], sat_d[bas:son], st_d[bas:son] = ayar
    yon = np.zeros(len(d), dtype=int)
    for (al, sat), y in yonler.items():
        m = (al_d == al) & (sat_d == sat); yon[m] = y[m]
    return yon, st_d


# ============================================================================ portfoy simulasyonu
def portfoy(veriler, lev, aralik, kayma, azami_maruziyet=None, karar_dk=None):
    """veriler: {sembol: DataFrame(open, high, low, close, atr, hava, yon, st)}. Tek kasa, canli robotla ayni para kurallari."""
    semboller = list(veriler)
    zaman = sorted(set().union(*[set(v.index) for v in veriler.values()]))
    zaman = pd.DatetimeIndex(zaman)
    T, N = len(zaman), len(semboller)
    def dizi(kol, bos=np.nan):
        m = np.full((T, N), bos, dtype=float)
        for j, s in enumerate(semboller):
            v = veriler[s][kol].reindex(zaman).values; m[:, j] = np.where(pd.isna(v), bos, v)
        return m
    O, H, L, C, A, ST = (dizi(k) for k in ("open", "high", "low", "close", "atr", "st"))
    Y, HV = dizi("yon", 0).astype(int), dizi("hava", 0).astype(int)
    son_fiyat = np.full(N, np.nan)
    bar_dk = DAKIKA[aralik]; bekleme = max(1, 60 // bar_dk)            # canli: stop/kar al sonrasi 1 saat bekleme
    karar = None if not karar_dk or karar_dk <= bar_dk else karar_dk
    maliyet = [0.0]   # odenen ucret + kayma ($)
    nakit = BASLANGIC; poz = {}; islemler = []; ozk = np.zeros(T); acik_sayi = np.zeros(T); soguma = np.zeros(N, dtype=int)
    tasfiye = 0.9 / lev

    def kapat(j, px, t, neden):
        nonlocal nakit
        p = poz.pop(j); kz = p["yon"] * (px - p["giris"]) / p["giris"] * p["m"] * lev
        if neden != "Tasfiye" and kz <= -p["m"]: neden = "Tasfiye"
        ucret = p["m"] * lev * FEE; maliyet[0] += ucret + p["m"] * lev * kayma
        nakit += max(0.0, p["m"] + kz) - ucret
        net = max(-p["m"], kz) - ucret - p["ucret"]
        islemler.append({"sembol": demo.kisa(semboller[j]), "yon": p["yon"], "hava": HAVA_KOD[p["hava"]],
                         "giris_t": zaman[p["t"]].isoformat(), "cikis_t": zaman[t].isoformat(), "giris": p["giris"],
                         "cikis": px, "teminat": round(p["m"], 4), "net": net, "neden": neden, "mum": t - p["t"]})
        if neden in ("Zarar durdur", "Kâr al", "Tasfiye"): soguma[j] = t + bekleme

    for t in range(T):
        # 1) acik pozisyonlarda bu mumun icinde stop / kar al / tasfiye
        for j in list(poz):
            o, h, l = O[t, j], H[t, j], L[t, j]
            if np.isnan(o): continue
            p = poz[j]; liq = p["giris"] * (1 - p["yon"] * tasfiye)
            if p["yon"] > 0:
                kotu, iyi = l, h
                durak = max(p["stop"], liq)
                if o <= durak: kapat(j, o * (1 - kayma), t, "Tasfiye" if o <= liq else "Zarar durdur")
                elif kotu <= durak: kapat(j, durak * (1 - kayma), t, "Tasfiye" if durak == liq else "Zarar durdur")
                elif iyi >= p["tp"]: kapat(j, max(o, p["tp"]) * (1 - kayma), t, "Kâr al")
            else:
                kotu, iyi = h, l
                durak = min(p["stop"], liq)
                if o >= durak: kapat(j, o * (1 + kayma), t, "Tasfiye" if o >= liq else "Zarar durdur")
                elif kotu >= durak: kapat(j, durak * (1 + kayma), t, "Tasfiye" if durak == liq else "Zarar durdur")
                elif iyi <= p["tp"]: kapat(j, min(o, p["tp"]) * (1 + kayma), t, "Kâr al")
        gecerli = ~np.isnan(C[t]); son_fiyat[gecerli] = C[t][gecerli]
        def ozkaynak():
            return nakit + sum(p["m"] + p["yon"] * (son_fiyat[j] - p["giris"]) / p["giris"] * p["m"] * lev for j, p in poz.items())
        # 2) mum kapanisinda karar (canli robot gibi kapanis fiyatindan)
        dk_sayac = zaman[t].value // 60_000_000_000 + bar_dk          # mumun kapanis dakikasi (epoch'tan beri)
        karar_ani = karar is None or dk_sayac % karar == 0
        if karar_ani:
            aday = gecerli & (Y[t] != 0)
            for j in poz: aday[j] = aday[j] or gecerli[j]
            for j in np.nonzero(aday)[0]:
                y = Y[t, j]; px = C[t, j]
                if j in poz and y == -poz[j]["yon"]: kapat(j, px * (1 - poz[j]["yon"] * kayma), t, "Ters sinyal")
                if j in poz or not y or soguma[j] > t: continue
                oz = ozkaynak()
                m = min(nakit * 0.98, oz * RISK)
                if azami_maruziyet:
                    simdiki = sum(p["m"] for p in poz.values()) * lev
                    m = min(m, max(0.0, (azami_maruziyet * oz - simdiki) / lev))
                if m < 1: continue
                giris = px * (1 + y * kayma); ucret = m * lev * FEE; nakit -= m + ucret
                maliyet[0] += ucret + m * lev * kayma
                mesafe = min(ST[t, j] * A[t, j] / px, 0.10); kat = 1 if HV[t, j] == 0 else 2
                poz[j] = {"yon": y, "giris": giris, "m": m, "ucret": ucret, "t": t, "hava": HV[t, j],
                          "stop": giris * (1 - y * mesafe), "tp": giris * (1 + y * kat * mesafe)}
        ozk[t] = ozkaynak(); acik_sayi[t] = len(poz)
    for j in list(poz):   # donem sonu: acik kalanlari son fiyattan kapat
        kapat(j, son_fiyat[j], T - 1, "Dönem sonu")
    ozk[-1] = nakit
    return pd.Series(ozk, index=zaman), islemler, float(acik_sayi.mean()), maliyet[0]


# ============================================================================ rapor
def ozet(ozk, islemler, btc, ort_acik, maliyet=0.0):
    gunluk = ozk.resample("1D").last().dropna()
    g = gunluk.pct_change().dropna()
    sharpe = float(g.mean() / g.std() * np.sqrt(365)) if len(g) > 2 and g.std() > 0 else None
    tepe = ozk.cummax(); dd = float(((1 - ozk / tepe).max()) * 100)
    net = np.array([x["net"] for x in islemler]) if islemler else np.array([])
    kaz, kay = net[net > 0].sum(), -net[net <= 0].sum()
    btc_getiri = None
    if btc is not None and len(btc.dropna()):
        b = btc.dropna(); b = b[(b.index >= ozk.index[0]) & (b.index <= ozk.index[-1])]
        if len(b): btc_getiri = float((b.iloc[-1] / b.iloc[0] - 1) * 100)
    return {"son_bakiye": round(float(ozk.iloc[-1]), 2), "getiri_yuzde": round(float(ozk.iloc[-1] / BASLANGIC - 1) * 100, 2),
            "btc_al_tut_yuzde": None if btc_getiri is None else round(btc_getiri, 2),
            "sharpe": None if sharpe is None else round(sharpe, 2), "en_buyuk_dusus_yuzde": round(dd, 2),
            "islem": int(len(net)), "kazanma_orani": round(float((net > 0).mean() * 100), 1) if len(net) else None,
            "ort_islem_net": round(float(net.mean()), 4) if len(net) else None,
            "kar_faktoru": round(float(kaz / kay), 2) if kay > 0 else None, "ort_acik_pozisyon": round(ort_acik, 1),
            "maliyet": round(maliyet, 2), "brut_kz": round(float(net.sum()) + maliyet, 2) if len(net) else None}


def kirilim(islemler, anahtar):
    out = {}
    for x in islemler:
        k = anahtar(x); o = out.setdefault(k, {"n": 0, "kazanan": 0, "net": 0.0})
        o["n"] += 1; o["kazanan"] += int(x["net"] > 0); o["net"] += x["net"]
    for o in out.values():
        o["kazanma_orani"] = round(o["kazanan"] / o["n"] * 100, 1); o["net"] = round(o["net"], 2)
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["n"]))


def yazdir(sonuc):
    a = sonuc["ayarlar"]
    print(f"\n=== Backtest: {a['aralik']} mum, {sonuc['donem']['bas'][:10]} → {sonuc['donem']['son'][:10]} "
          f"({sonuc['donem']['gun']} gün), {len(sonuc['varliklar'])} varlık, mod {a['mod']}"
          f"{', 1s trend filtresi' if a['ust_filtre'] else ''}, ücret %{a['ucret'] * 100:.3f}, kayma %{a['kayma'] * 100:.2f} ===")
    print(f"{'Robot':10s} {'Bakiye':>9s} {'Getiri':>8s} {'BTC tut':>8s} {'Sharpe':>7s} {'Düşüş':>7s} {'İşlem':>6s} "
          f"{'Kazanma':>8s} {'K.fakt':>7s} {'Açık ort':>8s} {'Maliyet$':>9s} {'Brüt K/Z$':>10s}")
    for ad, r in sonuc["robotlar"].items():
        o = r["ozet"]; f = lambda v, s="": "–" if v is None else f"{v}{s}"
        print(f"{ad:10s} {o['son_bakiye']:>9.2f} {o['getiri_yuzde']:>7.2f}% {f(o['btc_al_tut_yuzde'], '%'):>8s} "
              f"{f(o['sharpe']):>7s} {o['en_buyuk_dusus_yuzde']:>6.2f}% {o['islem']:>6d} {f(o['kazanma_orani'], '%'):>8s} "
              f"{f(o['kar_faktoru']):>7s} {o['ort_acik_pozisyon']:>8} {o['maliyet']:>9.2f} {f(o['brut_kz']):>10s}")
    d = sonuc["robotlar"].get("Dengeli 3x") or next(iter(sonuc["robotlar"].values()))
    print("(Maliyet = ödenen ücret + kayma. Brüt K/Z = maliyetler hiç olmasaydı kapanan işlemlerin toplam kâr/zararı.)")
    print("\nHava ve yön kırılımı (Dengeli 3x): kurulum | işlem | kazanma | net $")
    for k, o in d["hava_yon"].items(): print(f"  {k:16s} {o['n']:>6d} {o['kazanma_orani']:>7.1f}% {o['net']:>9.2f}")
    print("Çıkış nedenleri:", ", ".join(f"{k} {o['n']}" for k, o in d["neden"].items()))
    en = sorted(d["coin"].items(), key=lambda kv: kv[1]["net"])
    if en:
        print("En kötü 3 coin:", ", ".join(f"{k} {o['net']:+.2f}$ ({o['n']})" for k, o in en[:3]))
        print("En iyi 3 coin: ", ", ".join(f"{k} {o['net']:+.2f}$ ({o['n']})" for k, o in en[::-1][:3]))
    if sonuc.get("dosya"): print(f"\nAyrıntılı rapor: {sonuc['dosya']}")


# ============================================================================ ana akis
def calistir(a, log=print):
    liste = varlik_listesi(a.varliklar, a.sunucu)
    global FEE
    kayma = a.kayma / 100; FEE = a.ucret / 100
    veriler, btc, atlanan = {}, None, []
    for sembol, ad, piyasa in liste:
        try:
            df = gecmis(sembol, piyasa, a.aralik, a.gun + a.isinma, a.veri, a.cevrimdisi)
            df = df[df.index >= df.index.max() - pd.Timedelta(days=a.gun + a.isinma)]
            if len(df) < 300: atlanan.append(f"{demo.kisa(sembol)} (az veri)"); continue
            d = hazirla(df, a.aralik, a.ust_filtre)
            if a.mod == "haftalik":
                d["yon"], d["st"] = haftalik_ayarlar(d, a.pencere, a.aralik, a.ust_filtre, kayma, log)
            else:
                d["yon"] = yon_dizisi(d["skor"].values, d["hava"].values, d["yat"].values, VARSAYILAN[0], VARSAYILAN[1],
                                      d["ust"].values if a.ust_filtre else None)
                d["st"] = VARSAYILAN[2]
            bas = d.index.max() - pd.Timedelta(days=a.gun)
            d = d[d.index >= bas]
            veriler[sembol] = d[["open", "high", "low", "close", "atr", "hava", "yon", "st"]]
            if sembol == "BTCUSDT": btc = d["close"]
            log(f"  {demo.kisa(sembol):6s} {len(d):>6d} mum hazır")
        except Exception as e:
            atlanan.append(f"{demo.kisa(sembol)} ({str(e)[:60]})")
    if not veriler: raise SystemExit("Hiç veri yok.")
    sonuc = {"zaman": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "ayarlar": {"aralik": a.aralik, "gun": a.gun, "mod": a.mod, "pencere": a.pencere, "ust_filtre": a.ust_filtre,
                         "kayma": kayma, "ucret": FEE, "risk": RISK, "azami_maruziyet": a.azami_maruziyet, "karar_dk": a.karar_dk},
             "varliklar": [demo.kisa(s) for s in veriler], "atlanan": atlanan, "robotlar": {}}
    for _, ad, lev in demo.ROBOTLAR:
        if lev not in a.kaldirac: continue
        ozk, islemler, ort, mal = portfoy(veriler, lev, a.aralik, kayma, a.azami_maruziyet, a.karar_dk)
        o = ozet(ozk, islemler, btc, ort, mal)
        isim = f"{ad} {lev}x"
        sonuc["robotlar"][isim] = {"ozet": o,
                                   "hava_yon": kirilim(islemler, lambda x: f"{x['hava'].lower()} {'long' if x['yon'] > 0 else 'short'}"),
                                   "neden": kirilim(islemler, lambda x: x["neden"]),
                                   "coin": kirilim(islemler, lambda x: x["sembol"]),
                                   "bakiye": [[int(t.timestamp()), round(float(v), 3)] for t, v in ozk.resample("1h").last().dropna().items()],
                                   "islemler": islemler}
        sonuc["donem"] = {"bas": ozk.index[0].isoformat(), "son": ozk.index[-1].isoformat(),
                          "gun": int((ozk.index[-1] - ozk.index[0]).days)}
    os.makedirs(RAPOR, exist_ok=True)
    yol = os.path.join(RAPOR, f"rapor_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{a.aralik}_{a.mod}.json")
    with open(yol, "w", encoding="utf-8") as f: json.dump(sonuc, f, ensure_ascii=False, default=float)
    sonuc["dosya"] = yol
    return sonuc


def argumanlar(argv=None):
    p = argparse.ArgumentParser(description="Sinyal Ofisi backtest (sahte para, gecmis veri)")
    p.add_argument("--aralik", default="15m", choices=list(DAKIKA))
    p.add_argument("--gun", type=int, default=180, help="test edilecek gun sayisi")
    p.add_argument("--isinma", type=int, default=10, help="gostergeler icin ekstra gecmis gun (200 mum + 1s filtre)")
    p.add_argument("--mod", default="sabit", choices=["sabit", "haftalik"])
    p.add_argument("--pencere", type=int, default=30, help="haftalik modda ayar secimi icin bakilan gecmis gun")
    p.add_argument("--ust-filtre", action="store_true", help="sadece 1 saatlik trend yonunde islem (15m icin)")
    p.add_argument("--kayma", type=float, default=0.02, help="her alim-satimda kayma, yuzde (0.02 = %%0,02)")
    p.add_argument("--ucret", type=float, default=FEE * 100, help="her alim ve satimda ucret, yuzde (varsayilan 0.05)")
    p.add_argument("--kaldirac", type=lambda s: [int(x) for x in s.split(",")], default=[1, 3, 5])
    p.add_argument("--azami-maruziyet", type=float, default=None,
                   help="toplam pozisyon / ozkaynak siniri (ornek 2 = en fazla 2 kat). Yoksa canli robottaki gibi sinirsiz")
    p.add_argument("--karar-dk", type=int, default=None, help="kac dakikada bir karar (canli robot: 60). Yoksa her mum")
    p.add_argument("--varliklar", default=None, help="virgulle: BTC,ETH,SOL. Yoksa 26 varligin hepsi")
    p.add_argument("--sunucu", default=None, help="varlik listesini canli robottan al, ornek http://1.2.3.4:8090")
    p.add_argument("--veri", default=VERI, help="mum onbellek klasoru")
    p.add_argument("--cevrimdisi", action="store_true", help="internete cikma, sadece onbellegi kullan")
    return p.parse_args(argv)


if __name__ == "__main__":
    a = argumanlar()
    print(f"Veri hazırlanıyor ({a.aralik}, {a.gun} gün)... İlk çalıştırmada indirme birkaç dakika sürebilir.")
    yazdir(calistir(a))
