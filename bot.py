#!/usr/bin/env python3
"""
Kripto ve Altin/Gumus Sinyal Botu  (SADECE SINYAL - gercek islem acmaz)

Takip edilenler: BTC, ETH, XRP, INJ (Binance spot) + Altin XAU, Gumus XAG (Binance vadeli).
Her varlik icin "AL", "SAT" veya "BEKLE" uretir ve nedenini yazar.
Sonuclari signals.json dosyasina yazar (3B panel bu dosyayi okuyabilir).

Kullanim:
    pip install pandas numpy requests
    python bot.py                 # Binance'ten canli veri ceker, bir kez calisir
    python bot.py --dongu 3600    # her saat tekrar calisir
    python bot.py --csv veri      # internet yerine yerel CSV klasorunu kullanir

API anahtari GEREKMEZ. Sadece Binance'in herkese acik fiyat verisi okunur.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

# ----------------------------------------------------------------------------
# Ayarlar
# ----------------------------------------------------------------------------
VARLIKLAR = [
    # sembol,    ad,              piyasa
    ("BTCUSDT", "Bitcoin",        "spot"),
    ("ETHUSDT", "Ethereum",       "spot"),
    ("XRPUSDT", "XRP",            "spot"),
    ("INJUSDT", "Injective",      "spot"),
    ("XAUUSDT", "Altin (ons)",    "futures"),
    ("XAGUSDT", "Gumus (ons)",    "futures"),
]
ZAMAN_DILIMI = "1d"      # gunluk mum. "4h" veya "1h" de olur ama test gunluk ile yapildi
AL_ESIGI = 3             # puan bu degere ulasirsa AL
SAT_ESIGI = -2           # puan bu degere inerse SAT
STOP_ATR = 2.0           # zarar durdur = giris - 2 x ATR
RISK_YUZDE = 1.0         # her islemde kasanin en fazla %1'i riske atilir

SPOT_URL = "https://api.binance.com/api/v3/klines"
FUT_URL = "https://fapi.binance.com/fapi/v1/klines"


# ----------------------------------------------------------------------------
# Veri
# ----------------------------------------------------------------------------
def binance_mum(sembol, piyasa, aralik=ZAMAN_DILIMI, limit=400):
    import requests
    url = SPOT_URL if piyasa == "spot" else FUT_URL
    r = requests.get(url, params={"symbol": sembol, "interval": aralik, "limit": limit}, timeout=15)
    r.raise_for_status()
    satirlar = r.json()
    df = pd.DataFrame(satirlar, columns=[
        "t", "open", "high", "low", "close", "volume", "ct", "qv", "n", "tb", "tq", "x"])
    df["date"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    # son mum henuz kapanmadiysa at (yarim mumla sinyal uretmeyelim)
    if len(df) and df["ct"].iloc[-1] > time.time() * 1000:
        df = df.iloc[:-1]
    return df[["date", "open", "high", "low", "close", "volume"]].set_index("date")


def csv_oku(yol):
    """Alpha Vantage formatindaki CSV'leri okur. Sadece kapanis olan dosyalari da destekler."""
    df = pd.read_csv(yol)
    tarih = "timestamp" if "timestamp" in df.columns else "date"
    df["date"] = pd.to_datetime(df[tarih])
    df = df.sort_values("date").set_index("date")
    if "close" not in df.columns:            # altin/gumus: sadece 'price'
        df["close"] = df["price"].astype(float)
        df["open"] = df["close"].shift(1).fillna(df["close"])
        df["high"] = df[["open", "close"]].max(axis=1)
        df["low"] = df[["open", "close"]].min(axis=1)
        df["volume"] = np.nan
    return df[["open", "high", "low", "close", "volume"]].astype(float)


# ----------------------------------------------------------------------------
# Gostergeler
# ----------------------------------------------------------------------------
def gostergeler(df):
    d = df.copy()
    c = d["close"]
    d["sma50"] = c.rolling(50).mean()
    d["sma200"] = c.rolling(200).mean()
    # RSI 14 (Wilder)
    fark = c.diff()
    kazanc = fark.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    kayip = (-fark.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 - 100 / (1 + kazanc / kayip.replace(0, np.nan))
    # MACD 12/26/9
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    d["macd"] = macd
    d["macd_sinyal"] = macd.ewm(span=9, adjust=False).mean()
    d["macd_hist"] = d["macd"] - d["macd_sinyal"]
    # Bollinger 20, 2 sapma
    orta = c.rolling(20).mean()
    sapma = c.rolling(20).std()
    d["bb_ust"] = orta + 2 * sapma
    d["bb_alt"] = orta - 2 * sapma
    # ATR 14
    onceki = c.shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - onceki).abs(), (d["low"] - onceki).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    # Hacim: bugunku hacim / son 20 gun ortalamasi
    d["hacim_orani"] = d["volume"] / d["volume"].rolling(20).mean()
    return d


def puanla(satir):
    """Bir mum icin puan ve Turkce gerekceler dondurur."""
    puan = 0
    neden = []
    c = satir["close"]

    # 1) Trend (en guclu agirlik)
    if c > satir["sma200"] and satir["sma50"] > satir["sma200"]:
        puan += 2; neden.append("Trend yukari: fiyat ve 50 gunluk ortalama, 200 gunlugun uzerinde")
    elif c < satir["sma200"] and satir["sma50"] < satir["sma200"]:
        puan -= 2; neden.append("Trend asagi: fiyat ve 50 gunluk ortalama, 200 gunlugun altinda")
    else:
        neden.append("Trend kararsiz")

    # 2) MACD momentumu
    if satir["macd_hist"] > 0:
        puan += 1; neden.append("MACD pozitif: momentum yukari")
    else:
        puan -= 1; neden.append("MACD negatif: momentum asagi")

    # 3) RSI
    r = satir["rsi"]
    if r < 30:
        puan += 1; neden.append(f"RSI {r:.0f}: asiri satilmis, tepki gelebilir")
    elif r > 70:
        puan -= 1; neden.append(f"RSI {r:.0f}: asiri alinmis, yorulma riski")
    else:
        neden.append(f"RSI {r:.0f}: normal bolgede")

    # 4) Bollinger
    if c < satir["bb_alt"]:
        puan += 1; neden.append("Fiyat Bollinger alt bandinin altinda: ucuzlamis")
    elif c > satir["bb_ust"]:
        puan -= 1; neden.append("Fiyat Bollinger ust bandinin uzerinde: pahalanmis")

    # 5) Hacim teyidi
    h = satir.get("hacim_orani", np.nan)
    if pd.notna(h) and h > 1.5:
        if c > satir["open"]:
            puan += 1; neden.append(f"Yukselis yuksek hacimle ({h:.1f}x ortalama)")
        elif c < satir["open"]:
            puan -= 1; neden.append(f"Dusus yuksek hacimle ({h:.1f}x ortalama)")

    if puan >= AL_ESIGI:
        sinyal = "AL"
    elif puan <= SAT_ESIGI:
        sinyal = "SAT"
    else:
        sinyal = "BEKLE"
    return sinyal, puan, neden


# ----------------------------------------------------------------------------
# Sinyal uretimi
# ----------------------------------------------------------------------------
def varlik_sinyali(sembol, ad, df):
    d = gostergeler(df).dropna(subset=["sma200", "rsi", "atr"])
    if d.empty:
        raise ValueError("200 gunluk ortalama icin yeterli veri yok")
    s = d.iloc[-1]
    sinyal, puan, neden = puanla(s)
    stop = s["close"] - STOP_ATR * s["atr"]
    stop_mesafe_yuzde = (s["close"] - stop) / s["close"] * 100
    pozisyon_yuzde = min(100.0, RISK_YUZDE / stop_mesafe_yuzde * 100)
    onceki = d["close"].iloc[-2] if len(d) > 1 else s["close"]

    def yuvarla(x, n=4):
        return None if pd.isna(x) else round(float(x), n)

    return {
        "symbol": sembol,
        "name": ad,
        "time": d.index[-1].isoformat(),
        "price": yuvarla(s["close"], 6),
        "change_pct": yuvarla((s["close"] / onceki - 1) * 100, 2),
        "signal": sinyal,            # "AL" | "SAT" | "BEKLE"
        "score": int(puan),          # -6 ile +6 arasi
        "reasons": neden,
        "indicators": {
            "sma50": yuvarla(s["sma50"]), "sma200": yuvarla(s["sma200"]),
            "rsi": yuvarla(s["rsi"], 1), "macd_hist": yuvarla(s["macd_hist"], 6),
            "bb_upper": yuvarla(s["bb_ust"]), "bb_lower": yuvarla(s["bb_alt"]),
            "atr": yuvarla(s["atr"], 6), "volume_ratio": yuvarla(s["hacim_orani"], 2),
        },
        "risk": {
            "stop_loss": yuvarla(stop, 6),
            "stop_distance_pct": yuvarla(stop_mesafe_yuzde, 2),
            "position_pct": yuvarla(pozisyon_yuzde, 1),   # kasanin yuzde kaci
        },
        "history": [yuvarla(x, 6) for x in d["close"].iloc[-30:]],  # son 30 kapanis (grafik icin)
    }


def calistir(csv_klasor=None, cikti="signals.json"):
    sonuc = []
    for sembol, ad, piyasa in VARLIKLAR:
        try:
            if csv_klasor:
                kisa = sembol.replace("USDT", "")
                df = csv_oku(os.path.join(csv_klasor, f"{kisa}.csv"))
                bugun = pd.Timestamp(datetime.now(timezone.utc).date())
                df = df[df.index < bugun]   # bugunun yarim mumunu kullanma
            else:
                df = binance_mum(sembol, piyasa)
            sonuc.append(varlik_sinyali(sembol, ad, df))
        except Exception as e:  # bir varlik bozulursa digerleri calismaya devam etsin
            sonuc.append({"symbol": sembol, "name": ad, "signal": "HATA", "error": str(e)})

    paket = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "timeframe": ZAMAN_DILIMI,
        "source": "csv" if csv_klasor else "binance",
        "disclaimer": "Yatirim tavsiyesi degildir. Bot gercek islem acmaz.",
        "assets": sonuc,
    }
    gecici = cikti + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        json.dump(paket, f, ensure_ascii=False, indent=2)
    os.replace(gecici, cikti)   # panel yarim dosya okumasin

    # Ekrana ozet
    print(f"\n=== Sinyaller ({paket['generated_at']}) ===")
    for a in sonuc:
        if a["signal"] == "HATA":
            print(f"{a['symbol']:8s} HATA: {a['error']}")
            continue
        print(f"{a['symbol']:8s} {a['price']:>12} {a['signal']:6s} puan {a['score']:+d}  "
              f"stop {a['risk']['stop_loss']}")
        for n in a["reasons"]:
            print(f"           - {n}")
    return paket


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Sinyal botu (gercek islem acmaz)")
    p.add_argument("--csv", help="Binance yerine bu klasordeki CSV'leri kullan")
    p.add_argument("--cikti", default="signals.json")
    p.add_argument("--dongu", type=int, default=0, help="saniye; 0 = bir kez calis")
    a = p.parse_args()
    while True:
        calistir(a.csv, a.cikti)
        if a.dongu <= 0:
            sys.exit(0)
        time.sleep(a.dongu)
