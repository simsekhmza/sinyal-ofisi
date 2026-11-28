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
OZ = ["rsi", "macd_n", "trend50", "trend200", "bbpos", "atr_n", "adx", "hacim", "r1", "r4", "r24", "saat", "gun", "btc_r24", "coin"]
OZ_AD = {"rsi": "RSI", "macd_n": "MACD", "trend50": "50 saatlik ortalamaya uzaklık", "trend200": "50/200 ortalama farkı",
         "bbpos": "Bollinger konumu", "atr_n": "Oynaklık (ATR)", "adx": "Trend gücü (ADX)", "hacim": "Hacim",
         "r1": "Son 1 saat getirisi", "r4": "Son 4 saat getirisi", "r24": "Son 24 saat getirisi", "saat": "Günün saati",
         "gun": "Haftanın günü", "btc_r24": "BTC'nin 24 saatlik hareketi", "coin": "Coinin kendi karakteri"}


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


def gecmis_mum(sembol, piyasa, saat=5000):
    """Binance'ten geriye dogru sayfa sayfa saatlik mum ceker."""
    url = bot.SPOT_URL if piyasa == "spot" else bot.FUT_URL
    lim = 1000 if piyasa == "spot" else 1500
    satirlar, bitis = [], None
    while len(satirlar) < saat:
        p = {"symbol": sembol, "interval": "1h", "limit": lim}
        if bitis: p["endTime"] = bitis
        r = requests.get(url, params=p, timeout=20); r.raise_for_status(); parca = r.json()
        if not parca: break
        satirlar = parca + satirlar; bitis = parca[0][0] - 1
        if len(parca) < lim: break
        time.sleep(0.2)
    df = pd.DataFrame(satirlar, columns=["t", "open", "high", "low", "close", "volume", "ct", "qv", "n", "tb", "tq", "x"])
    df = df.drop_duplicates("t")
    df["date"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    for c in ["open", "high", "low", "close", "volume"]: df[c] = df[c].astype(float)
    if len(df) and df["ct"].iloc[-1] > time.time() * 1000: df = df.iloc[:-1]
    return df[["date", "open", "high", "low", "close", "volume"]].set_index("date").sort_index()


def ozellikler(df, coin_no, btc_r24=None):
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
    d["coin"] = coin_no
    d["ileri"] = c.shift(-UFUK) / c - 1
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


def egit(varliklar, log=print):
    import lightgbm as lgb
    t0 = time.time(); kimlik = {}; parcalar = []; btc_r24 = None
    for no, (sembol, ad, piyasa) in enumerate(varliklar):
        try:
            df = gecmis_mum(sembol, piyasa)
            if sembol == "BTCUSDT": btc_r24 = df["close"].pct_change(24)
            kimlik[sembol] = no
            parcalar.append((sembol, no, df))
        except Exception as e:
            log(f"ml: {sembol} verisi alinamadi: {e}")
    tablo = []
    for sembol, no, df in parcalar:
        d = ozellikler(df, no, btc_r24); d["sembol"] = sembol; tablo.append(d)
    veri = pd.concat(tablo).dropna(subset=OZ[:-1] + ["ileri"])
    veri["y"] = (veri["ileri"] > 0).astype(int)
    sinir = veri.index.max() - pd.Timedelta(days=TEST_GUN)
    egitim = veri[veri.index < sinir - pd.Timedelta(hours=UFUK)]
    test = veri[veri.index >= sinir]
    ayar = dict(objective="binary", learning_rate=0.03, num_leaves=31, min_data_in_leaf=200, bagging_fraction=0.8,
                bagging_freq=1, feature_fraction=0.8, lambda_l2=1.0, verbose=-1, seed=7)
    def fit(x):
        return lgb.train(ayar, lgb.Dataset(x[OZ], x["y"], categorical_feature=["coin"]), num_boost_round=300)
    m = fit(egitim)
    p = m.predict(test[OZ])
    y, ileri = test["y"].values, test["ileri"].values
    n, isabet, getiri = _guvenli_skor(p, y, ileri)
    coinler = {}
    for sembol, no in kimlik.items():
        s = (test["sembol"] == sembol).values
        if s.sum() < 50: continue
        cn, ci, cg = _guvenli_skor(p[s], y[s], ileri[s])
        taban = float(max(y[s].mean(), 1 - y[s].mean()))   # "hep ayni yonu tahmin etseydik" isabeti
        coinler[sembol] = {"auc": _auc(y[s], p[s]), "n": cn, "isabet": ci, "getiri": cg, "taban": taban,
                           # model ancak bu tabani 2 puan gecerse ve ucretten sonra anlamli kazandirdiysa kullanilir
                           "kullan": bool(cn >= 30 and ci is not None and ci >= taban + 0.02 and cg is not None and cg > 0.0015)}
    # canli model: tum veriyle
    son = fit(veri)
    os.makedirs(os.path.dirname(MODEL), exist_ok=True)
    son.save_model(MODEL)
    onem = son.feature_importance(importance_type="gain")
    onem = sorted(zip(OZ, onem / onem.sum()), key=lambda x: -x[1])
    meta = {"egitim_zamani": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sure_sn": round(time.time() - t0),
            "ufuk_saat": UFUK, "satir": int(len(veri)), "egitim_satir": int(len(egitim)), "test_satir": int(len(test)),
            "test_gun": TEST_GUN, "test_baslangic": sinir.isoformat(), "kimlik": kimlik,
            "test": {"dogruluk": float(((p >= 0.5) == y).mean()), "auc": _auc(y, p), "emin_n": n, "emin_isabet": isabet,
                     "emin_getiri": getiri, "taban": float(y.mean())},
            "coinler": coinler,
            "onem": [{"oz": k, "ad": OZ_AD[k], "pay": round(float(v), 4)} for k, v in onem]}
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
            if os.path.exists(MODEL) and os.path.getmtime(MODEL) > self.yuklenme:
                self.booster = lgb.Booster(model_file=MODEL)
                with open(META, encoding="utf-8") as f: self.meta = json.load(f)
                self.yuklenme = os.path.getmtime(MODEL)
        except Exception as e:
            print("ml: model yuklenemedi", e)

    def yas_saat(self):
        if not self.meta: return None
        t = datetime.fromisoformat(self.meta["egitim_zamani"])
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600

    def olasilik(self, sembol, df, btc_r24):
        """df: o coinin saatlik mumlari (bot.binance_mum formatinda). Coin egitimde yoksa None."""
        if not self.booster or not self.meta or sembol not in self.meta["kimlik"]: return None
        d = ozellikler(df, self.meta["kimlik"][sembol], btc_r24)
        x = d[OZ].iloc[[-1]]
        if x[OZ[:-1]].isna().any(axis=1).iloc[0]: return None
        x = x.astype({"coin": "int"})
        return float(self.booster.predict(x)[0])

    def coin_kullan(self, sembol):
        return bool(self.meta and self.meta.get("coinler", {}).get(sembol, {}).get("kullan"))
