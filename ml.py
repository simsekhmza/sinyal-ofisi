#!/usr/bin/env python3
"""
Sinyal Ofisi makine ogrenmesi modeli (LightGBM).

Soru: "Bu coin onumuzdeki 4 saatte yukselir mi?"  Cevap: 0-1 arasi olasilik.
- Veri: her coinin Binance'ten ~5000 saatlik (yaklasik 7 ay) mumu.
- Ozellikler: RSI, MACD, trend uzakliklari, Bollinger konumu, ATR, ADX, hacim, son 1/4/24 saat getirisi,
  gunun saati, haftanin gunu, BTC'nin 24 saatlik getirisi, coin kimligi (her coinin kendi davranisi).
- Durust test: son 30 gun egitime HIC girmez; model once oncesiyle egitilir, o 30 gunde sinanir.
  Sonra tum veriyle yeniden egitilip canlida kullanilir.
- Coin bazinda: test doneminde modelin o coinde tutarli olup olmadigi olculur; tutmayan coinde model kullanilmaz.
"""
import json, os, time
from datetime import datetime, timezone
import numpy as np
import pandas as pd
import requests
import bot

KOK = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(KOK, "data", "model.txt")
META = os.path.join(KOK, "data", "model_meta.json")
UFUK = 4                # kac saat sonrasini tahmin ediyor
TEST_GUN = 30
GUVEN_UST, GUVEN_ALT = 0.58, 0.42
OZ = ["rsi", "macd_n", "trend50", "trend200", "bbpos", "atr_n", "adx", "hacim", "r1", "r4", "r24", "saat", "gun", "btc_r24",
      "taker", "taker24", "funding", "funding_ort", "coin"]
ZORUNLU = ["rsi", "macd_n", "trend50", "trend200", "bbpos", "atr_n", "adx", "r1", "r4", "r24", "btc_r24"]
OZ_AD = {"rsi": "RSI", "macd_n": "MACD", "trend50": "50 saatlik ortalamaya uzaklık", "trend200": "50/200 ortalama farkı",
         "bbpos": "Bollinger konumu", "atr_n": "Oynaklık (ATR)", "adx": "Trend gücü (ADX)", "hacim": "Hacim",
         "r1": "Son 1 saat getirisi", "r4": "Son 4 saat getirisi", "r24": "Son 24 saat getirisi", "saat": "Günün saati",
         "gun": "Haftanın günü", "btc_r24": "BTC'nin 24 saatlik hareketi", "coin": "Coinin kendi karakteri",
         "taker": "Alıcı baskısı (son saat)", "taker24": "Alıcı baskısı (24 saat)", "funding": "Funding oranı",
         "funding_ort": "Funding oranı (3 gün ort.)"}


def adx(d, n=14):
    h, l, c = d["high"], d["low"], d["close"]
    yukari, asagi = h.diff(), -l.diff()
    pdm = ((yukari > asagi) & (yukari > 0)) * yukari
    mdm = ((asagi > yukari) & (asagi > 0)) * asagi
    tr = np.maximum(h - l, np.maximum((h - c.shift()).abs(), (l - c.shift()).abs()))
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / atr
    mdi = 100 * mdm.ewm(alpha=1 / n, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


KOLON = ["t", "open", "high", "low", "close", "volume", "ct", "qv", "n", "tb", "tq", "x"]
ONBELLEK = os.path.join(KOK, "data", "mumlar")
GECMIS_SAAT = 17520     # 2 yil


def _df(satirlar):
    df = pd.DataFrame(satirlar, columns=KOLON).drop_duplicates("t")
    df["date"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    for c in ["open", "high", "low", "close", "volume", "tb"]: df[c] = df[c].astype(float)
    if len(df) and df["ct"].iloc[-1] > time.time() * 1000: df = df.iloc[:-1]   # kapanmamis mum
    return df[["date", "open", "high", "low", "close", "volume", "tb"]].set_index("date").sort_index()


def _istek(url, p):
    for deneme in range(3):
        try:
            r = requests.get(url, params=p, timeout=20)
        except requests.RequestException:
            if deneme == 2: raise
            time.sleep(2); continue
        if r.status_code in (418, 429) or r.status_code >= 500:
            if deneme == 2: r.raise_for_status()
            time.sleep(10); continue
        r.raise_for_status(); return r.json()   # 4xx (ornegin vadelisi olmayan coin): hemen hata


def canli_mum(sembol, piyasa, limit=700):
    url = bot.SPOT_URL if piyasa == "spot" else bot.FUT_URL
    return _df(_istek(url, {"symbol": sembol, "interval": "1h", "limit": limit}))


def gecmis_mum(sembol, piyasa, saat=GECMIS_SAAT):
    """2 yillik saatlik mum. Diskte onbellek tutar; sonraki gunlerde sadece yeni mumlar iner."""
    url = bot.SPOT_URL if piyasa == "spot" else bot.FUT_URL
    lim = 1000 if piyasa == "spot" else 1500
    yol = os.path.join(ONBELLEK, sembol + ".pkl")
    try: eski = pd.read_pickle(yol)
    except Exception: eski = None
    satirlar = []
    if eski is not None and len(eski):
        bas = int(eski.index[-1].timestamp() * 1000) + 1
        while True:
            parca = _istek(url, {"symbol": sembol, "interval": "1h", "limit": lim, "startTime": bas})
            if not parca: break
            satirlar += parca; bas = parca[-1][0] + 1
            if len(parca) < lim: break
            time.sleep(0.2)
        yeni = _df(satirlar) if satirlar else eski.iloc[:0]
        df = pd.concat([eski, yeni]); df = df[~df.index.duplicated(keep="last")]
    else:
        bitis = None
        while len(satirlar) < saat:
            p = {"symbol": sembol, "interval": "1h", "limit": lim}
            if bitis: p["endTime"] = bitis
            parca = _istek(url, p)
            if not parca: break
            satirlar = parca + satirlar; bitis = parca[0][0] - 1
            if len(parca) < lim: break
            time.sleep(0.2)
        df = _df(satirlar)
    df = df.sort_index().iloc[-saat:]
    os.makedirs(ONBELLEK, exist_ok=True); df.to_pickle(yol)
    return df


def funding(sembol, gun=730):
    """Vadeli piyasada funding orani gecmisi (8 saatte bir). Vadelisi olmayan coinde bos seri."""
    yol = os.path.join(ONBELLEK, sembol + "_funding.pkl")
    try: eski = pd.read_pickle(yol)
    except Exception: eski = pd.Series(dtype=float)
    sinir = (time.time() - gun * 86400) * 1000; satirlar = []
    try:
        if len(eski):
            parca = _istek("https://fapi.binance.com/fapi/v1/fundingRate", {"symbol": sembol, "limit": 1000,
                                                                          "startTime": int(eski.index[-1].timestamp() * 1000) + 1})
            satirlar = parca or []
        else:
            bitis = None
            while True:
                p = {"symbol": sembol, "limit": 1000}
                if bitis: p["endTime"] = bitis
                parca = _istek("https://fapi.binance.com/fapi/v1/fundingRate", p)
                if not parca: break
                satirlar = parca + satirlar; bitis = parca[0]["fundingTime"] - 1
                if len(parca) < 1000 or parca[0]["fundingTime"] < sinir: break
                time.sleep(0.2)
    except requests.HTTPError:
        return eski   # bu coinin vadelisi yok
    if satirlar:
        yeni = pd.Series([float(x["fundingRate"]) for x in satirlar],
                         index=pd.to_datetime([x["fundingTime"] for x in satirlar], unit="ms", utc=True))
        eski = pd.concat([eski, yeni]); eski = eski[~eski.index.duplicated(keep="last")].sort_index()
        os.makedirs(ONBELLEK, exist_ok=True); eski.to_pickle(yol)
    return eski


def canli_funding(sembol):
    try:
        parca = _istek("https://fapi.binance.com/fapi/v1/fundingRate", {"symbol": sembol, "limit": 30})
        return pd.Series([float(x["fundingRate"]) for x in parca],
                         index=pd.to_datetime([x["fundingTime"] for x in parca], unit="ms", utc=True))
    except Exception:
        return pd.Series(dtype=float)


def ozellikler(df, coin_no, btc_r24=None, fund=None):
    d = bot.gostergeler(df)
    d["adx"] = adx(d)
    c = d["close"]
    d["macd_n"] = d["macd_hist"] / c
    d["trend50"] = c / d["sma50"] - 1
    d["trend200"] = d["sma50"] / d["sma200"] - 1
    d["bbpos"] = (c - d["bb_alt"]) / (d["bb_ust"] - d["bb_alt"]).replace(0, np.nan)
    d["atr_n"] = d["atr"] / c
    d["hacim"] = d["hacim_orani"].fillna(1.0)
    d["r1"], d["r4"], d["r24"] = c.pct_change(1), c.pct_change(4), c.pct_change(24)
    d["saat"], d["gun"] = d.index.hour, d.index.dayofweek
    d["btc_r24"] = btc_r24.reindex(d.index).ffill() if btc_r24 is not None else d["r24"]
    # alici baskisi: islemlerin ne kadari piyasa fiyatindan ALIM ile gerceklesti
    if "tb" in d: d["taker"] = (d["tb"] / d["volume"].replace(0, np.nan)).fillna(0.5)
    else: d["taker"] = 0.5
    d["taker24"] = d["taker"].rolling(24).mean()
    if fund is not None and len(fund):
        f = fund.reindex(d.index.union(fund.index)).ffill().reindex(d.index)
        d["funding"] = f; d["funding_ort"] = f.rolling(72, min_periods=8).mean()
    else:
        d["funding"] = np.nan; d["funding_ort"] = np.nan
    d["coin"] = coin_no
    d["ileri"] = c.shift(-UFUK) / c - 1
    # hedef: ucreti karsilayan buyuk hareket. Kucuk kipirtilar egitimden cikarilir.
    esik = np.maximum(0.004, 1.5 * d["atr_n"])
    d["y"] = np.where(d["ileri"] > esik, 1.0, np.where(d["ileri"] < -esik, 0.0, np.nan))
    d.loc[d["ileri"].isna(), "y"] = np.nan
    return d


def _auc(y, p):
    y = np.asarray(y); p = np.asarray(p); pos = y.sum(); neg = len(y) - pos
    if pos == 0 or neg == 0: return None
    sira = pd.Series(p).rank().values
    return float((sira[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def _guvenli_skor(p, y, ileri):
    """Modelin emin oldugu tahminlerdeki isabet ve ortalama getiri (yon x 4 saatlik getiri, ucret dusulmus)."""
    uzun, kisa = p >= GUVEN_UST, p <= GUVEN_ALT
    n = int(uzun.sum() + kisa.sum())
    if n == 0: return 0, None, None
    dogru = int((y[uzun] == 1).sum() + (y[kisa] == 0).sum())
    getiri = float(np.concatenate([ileri[uzun], -ileri[kisa]]).mean() - 0.001)
    return n, dogru / n, getiri


# ---------------------------------------------------------------- emir defteri kaydi
EMIR = os.path.join(KOK, "data", "emir")
OB_OZ = ["ob_denge05", "ob_denge1", "ob_spread", "ob_duvar"]
OB_AD = {"ob_denge05": "Emir defteri dengesi (%0,5)", "ob_denge1": "Emir defteri dengesi (%1)",
         "ob_spread": "Alış-satış farkı (spread)", "ob_duvar": "En büyük duvarın yönü"}


def emir_defteri(sembol, piyasa):
    """O anki emir defterinden ozet: fiyata yakin alici/satici agirligi (-1..+1), spread, en buyuk duvarin yonu."""
    url = "https://api.binance.com/api/v3/depth" if piyasa == "spot" else "https://fapi.binance.com/fapi/v1/depth"
    j = _istek(url, {"symbol": sembol, "limit": 100})
    bids = np.array(j["bids"], dtype=float); asks = np.array(j["asks"], dtype=float)
    if not len(bids) or not len(asks): return None
    orta = (bids[0, 0] + asks[0, 0]) / 2
    def denge(oran):
        b = (bids[bids[:, 0] >= orta * (1 - oran)] .prod(axis=1)).sum()
        a = (asks[asks[:, 0] <= orta * (1 + oran)].prod(axis=1)).sum()
        return float((b - a) / (b + a)) if b + a else 0.0
    bmax, amax = (bids[:, 0] * bids[:, 1]).max(), (asks[:, 0] * asks[:, 1]).max()
    return {"denge05": denge(0.005), "denge1": denge(0.01), "spread": float((asks[0, 0] - bids[0, 0]) / orta),
            "duvar": float((bmax - amax) / (bmax + amax)), "orta": float(orta)}


class EmirKaydi:
    """Dakikalik olcumleri biriktirir, saat dolunca ortalamasini diske yazar."""
    def __init__(self): self.tampon = {}; self.son = {}

    def ekle(self, sembol, o):
        saat = pd.Timestamp.now(tz="UTC").floor("h")
        t = self.tampon.setdefault(sembol, {"saat": saat, "satir": []})
        if t["saat"] != saat:
            self._yaz(sembol, t); t["saat"], t["satir"] = saat, []
        t["satir"].append(o); self.son[sembol] = o

    def _yaz(self, sembol, t):
        if not t["satir"]: return
        ort = {k: float(np.mean([x[k] for x in t["satir"]])) for k in ("denge05", "denge1", "spread", "duvar")}
        yol = os.path.join(EMIR, sembol + ".pkl")
        try: df = pd.read_pickle(yol)
        except Exception: df = pd.DataFrame(columns=OB_OZ)
        df.loc[t["saat"]] = [ort["denge05"], ort["denge1"], ort["spread"], ort["duvar"]]
        os.makedirs(EMIR, exist_ok=True); df.sort_index().to_pickle(yol + ".tmp"); os.replace(yol + ".tmp", yol)


def emir_gecmisi(sembol):
    try: return pd.read_pickle(os.path.join(EMIR, sembol + ".pkl"))
    except Exception: return None


def ob_ekle(d, ob):
    """Saatlik emir defteri ortalamalari: saat t'nin ortalamasi, t+1 mumunun basinda bilinir."""
    for k in OB_OZ: d[k] = np.nan
    if ob is not None and len(ob):
        x = ob.copy(); x.index = x.index + pd.Timedelta(hours=1)
        x = x[~x.index.duplicated()].reindex(d.index)
        for k in OB_OZ: d[k] = x[k].astype(float)
    return d


def egit(varliklar, log=print, kaynak="sunucu"):
    """kaynak: "sunucu" ya da "mac". Mac'te egitilen model sunucuya kopyalaninca robot onu kendiliginden yukler."""
    import lightgbm as lgb
    t0 = time.time(); kimlik = {}; parcalar = []; btc_r24 = None
    for no, (sembol, ad, piyasa) in enumerate(varliklar):
        try:
            df = gecmis_mum(sembol, piyasa)
            if sembol == "BTCUSDT": btc_r24 = df["close"].pct_change(24)
            try: fund = funding(sembol)
            except Exception: fund = None
            kimlik[sembol] = no
            parcalar.append((sembol, no, df, fund))
        except Exception as e:
            log(f"ml: {sembol} verisi alinamadi: {e}")
    tablo = []
    for sembol, no, df, fund in parcalar:
        d = ozellikler(df, no, btc_r24, fund); d = ob_ekle(d, emir_gecmisi(sembol)); d["sembol"] = sembol; tablo.append(d)
    veri = pd.concat(tablo).dropna(subset=ZORUNLU + ["ileri"])
    # emir defteri ozellikleri ancak en az 14 gunluk kayit birikince modele girer
    ob_gun = veri.dropna(subset=["ob_denge1"]).index.normalize().nunique() if "ob_denge1" in veri else 0
    ozler = OZ[:-1] + (OB_OZ if ob_gun >= 14 else []) + ["coin"]
    sinir = veri.index.max() - pd.Timedelta(days=TEST_GUN)
    egitim = veri[(veri.index < sinir - pd.Timedelta(hours=UFUK)) & veri["y"].notna()]
    test = veri[veri.index >= sinir]
    ayar = dict(objective="binary", learning_rate=0.03, num_leaves=31, min_data_in_leaf=300, bagging_fraction=0.8,
                bagging_freq=1, feature_fraction=0.7, lambda_l2=2.0, verbose=-1, seed=7, num_threads=0)
    def fit(x):
        return lgb.train(ayar, lgb.Dataset(x[ozler], x["y"], categorical_feature=["coin"]), num_boost_round=400)
    m = fit(egitim)
    p = m.predict(test[ozler])
    yon = (test["ileri"].values > 0).astype(int); ileri = test["ileri"].values
    buyuk = test["y"].notna().values; yb = test["y"].values[buyuk].astype(int)
    n, isabet, getiri = _guvenli_skor(p, yon, ileri)
    coinler = {}
    for sembol, no in kimlik.items():
        s_ = (test["sembol"] == sembol).values
        if s_.sum() < 50: continue
        cn, ci, cg = _guvenli_skor(p[s_], yon[s_], ileri[s_])
        taban = float(max(yon[s_].mean(), 1 - yon[s_].mean()))   # "hep ayni yonu tahmin etseydik" isabeti
        coinler[sembol] = {"auc": _auc(yon[s_], p[s_]), "n": cn, "isabet": ci, "getiri": cg, "taban": taban,
                           # model ancak bu tabani 2 puan gecerse ve ucretten sonra anlamli kazandirdiysa kullanilir
                           "kullan": bool(cn >= 30 and ci is not None and ci >= taban + 0.02 and cg is not None and cg > 0.0015)}
    son = fit(veri[veri["y"].notna()])
    os.makedirs(os.path.dirname(MODEL), exist_ok=True)
    son.save_model(MODEL + ".tmp"); os.replace(MODEL + ".tmp", MODEL)   # robot yarim dosya okumasin
    onem = son.feature_importance(importance_type="gain")
    onem = sorted(zip(ozler, onem / onem.sum()), key=lambda x: -x[1])
    ad = {**OZ_AD, **OB_AD}
    meta = {"egitim_zamani": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kaynak": kaynak, "sure_sn": round(time.time() - t0),
            "ufuk_saat": UFUK, "hedef": "Ücreti karşılayan büyük hareket (en az %0,4 ya da 1,5 ATR)",
            "satir": int(len(veri)), "egitim_satir": int(len(egitim)), "test_satir": int(len(test)),
            "gun": int((veri.index.max() - veri.index.min()).days), "test_gun": TEST_GUN, "test_baslangic": sinir.isoformat(),
            "kimlik": kimlik, "ozler": ozler, "ob_gun": int(ob_gun), "ob_aktif": ob_gun >= 14,
            "test": {"dogruluk": float(((p >= 0.5) == yon).mean()), "buyuk_dogruluk": float(((p[buyuk] >= 0.5) == yb).mean()) if buyuk.any() else None,
                     "buyuk_taban": float(max(yb.mean(), 1 - yb.mean())) if buyuk.any() else None,
                     "auc": _auc(yon, p), "emin_n": n, "emin_isabet": isabet, "emin_getiri": getiri, "taban": float(yon.mean())},
            "coinler": coinler,
            "onem": [{"oz": k, "ad": ad.get(k, k), "pay": round(float(v), 4)} for k, v in onem]}
    with open(META + ".tmp", "w", encoding="utf-8") as f: json.dump(meta, f, ensure_ascii=False)
    os.replace(META + ".tmp", META)
    log(f"ml: egitim bitti, {len(veri)} satir, test AUC {meta['test']['auc']}, {meta['sure_sn']} sn")
    return meta


class Tahminci:
    """Kayitli modeli yukler ve son mum icin olasilik verir."""
    def __init__(self):
        self.booster, self.meta, self.yuklenme = None, None, 0

    def yukle(self):
        try:
            import lightgbm as lgb
            # meta dosyasi her zaman modelden SONRA yazilir; onun degismesi "yeni model hazir" demektir
            if os.path.exists(MODEL) and os.path.exists(META) and os.path.getmtime(META) > self.yuklenme:
                zaman = os.path.getmtime(META)
                booster = lgb.Booster(model_file=MODEL)
                with open(META, encoding="utf-8") as f: meta = json.load(f)
                self.booster, self.meta, self.yuklenme = booster, meta, zaman
        except Exception as e:
            print("ml: model yuklenemedi", e)

    def kaynak(self):
        return (self.meta or {}).get("kaynak", "sunucu")

    def yas_saat(self):
        if not self.meta: return None
        t = datetime.fromisoformat(self.meta["egitim_zamani"])
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600

    def olasilik(self, sembol, df, btc_r24, fund=None):
        """df: o coinin saatlik mumlari (canli_mum). Coin egitimde yoksa veya model eski formattaysa None."""
        if not self.booster or not self.meta or sembol not in self.meta["kimlik"] or "ozler" not in self.meta: return None
        ozler = self.meta["ozler"]
        d = ozellikler(df, self.meta["kimlik"][sembol], btc_r24, fund); d = ob_ekle(d, emir_gecmisi(sembol))
        x = d[ozler].iloc[[-1]]
        if x[ZORUNLU].isna().any(axis=1).iloc[0]: return None
        return float(self.booster.predict(x.astype({"coin": "int"}))[0])

    def coin_kullan(self, sembol):
        return bool(self.meta and self.meta.get("coinler", {}).get(sembol, {}).get("kullan"))
