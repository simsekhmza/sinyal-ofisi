#!/usr/bin/env python3
"""
Anahtar gerektirmeyen piyasa nabzi:
- Korku ve Acgozluluk Endeksi (alternative.me)
- CoinDesk ve Cointelegraph RSS basliklari: hangi coin konusuluyor, basliklar olumlu mu olumsuz mu
Basit bir kelime sozluguyle skor verir (-1 .. +1). Ileride Claude ile daha ince yorum eklenebilir.
"""
import re, time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import requests

KAYNAKLAR = [("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
             ("Cointelegraph", "https://cointelegraph.com/rss")]
OLUMLU = """surge surges soar soars rally rallies jump jumps gain gains climb climbs rise rises bullish record high highs
breakout approve approved approval inflow inflows adopt adoption partnership upgrade launch launches buy buys accumulate
accumulates rebound rebounds recover recovers outperform boost boosts""".split()
OLUMSUZ = """crash crashes plunge plunges drop drops fall falls slump slumps tumble tumbles sink sinks bearish hack hacked
exploit exploited lawsuit sue sued ban bans banned outflow outflows liquidation liquidations fraud delist delisting
selloff sell-off dump dumps warning risk risks fear fears probe investigation lose loses losses decline declines""".split()
ADLAR = {"BTC": ["bitcoin", "btc"], "ETH": ["ethereum", "ether", "eth"], "XRP": ["xrp", "ripple"], "INJ": ["injective", "inj"],
         "ALTIN": ["gold"], "GÜMÜŞ": ["silver"], "BNB": ["bnb", "binance coin"], "SOL": ["solana", "sol"], "TRX": ["tron", "trx"],
         "DOGE": ["dogecoin", "doge"], "ADA": ["cardano", "ada"], "LINK": ["chainlink"], "XLM": ["stellar", "xlm"],
         "BCH": ["bitcoin cash", "bch"], "SUI": ["sui"], "AVAX": ["avalanche", "avax"], "LTC": ["litecoin", "ltc"],
         "HBAR": ["hedera", "hbar"], "TON": ["toncoin"], "SHIB": ["shiba", "shib"], "DOT": ["polkadot"], "UNI": ["uniswap"],
         "NEAR": ["near protocol"], "AAVE": ["aave"], "PEPE": ["pepe"], "APT": ["aptos"], "ICP": ["internet computer"],
         "ZEC": ["zcash", "zec"], "HYPE": ["hyperliquid"], "ETC": ["ethereum classic"]}


def korku_endeksi():
    r = requests.get("https://api.alternative.me/fng/", params={"limit": 2}, timeout=15); r.raise_for_status()
    v = r.json()["data"]
    cevir = {"Extreme Fear": "Aşırı korku", "Fear": "Korku", "Neutral": "Nötr", "Greed": "Açgözlülük", "Extreme Greed": "Aşırı açgözlülük"}
    return {"value": int(v[0]["value"]), "label": cevir.get(v[0]["value_classification"], v[0]["value_classification"]),
            "prev": int(v[1]["value"]) if len(v) > 1 else None}


def baslik_skoru(metin):
    kel = re.findall(r"[a-z\-]+", metin.lower())
    a = sum(1 for k in kel if k in OLUMLU); b = sum(1 for k in kel if k in OLUMSUZ)
    return 0.0 if a + b == 0 else (a - b) / (a + b)


def coinleri_bul(metin, semboller):
    m = " " + re.sub(r"[^a-z0-9 ]", " ", metin.lower()) + " "
    bulunan = []
    for s in semboller:
        for ad in ADLAR.get(s, [s.lower()]):
            if f" {ad} " in m: bulunan.append(s); break
    return bulunan


def basliklar(semboller, saat=24):
    sinir = time.time() - saat * 3600; out = []
    for kaynak, url in KAYNAKLAR:
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (sinyal-ofisi)"}); r.raise_for_status()
            for it in ET.fromstring(r.content).iter("item"):
                baslik = (it.findtext("title") or "").strip(); link = (it.findtext("link") or "").strip()
                try: t = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
                except Exception: t = time.time()
                if t < sinir or not baslik: continue
                out.append({"t": int(t), "kaynak": kaynak, "baslik": baslik[:200],
                            "link": link if link.startswith("https://") else "",
                            "skor": round(baslik_skoru(baslik), 2), "coinler": coinleri_bul(baslik, semboller)})
        except Exception as e:
            print("haber alinamadi", kaynak, e)
    out.sort(key=lambda x: -x["t"])
    return out


def nabiz(semboller):
    sonuc = {"zaman": int(time.time()), "korku": None, "basliklar": [], "coin": {}, "piyasa_skor": None}
    try: sonuc["korku"] = korku_endeksi()
    except Exception as e: print("korku endeksi alinamadi", e)
    b = basliklar(semboller); sonuc["basliklar"] = b[:40]
    if b: sonuc["piyasa_skor"] = round(sum(x["skor"] for x in b) / len(b), 2)
    for s in semboller:
        ilgili = [x["skor"] for x in b if s in x["coinler"]]
        if ilgili: sonuc["coin"][s] = {"n": len(ilgili), "skor": round(sum(ilgili) / len(ilgili), 2)}
    return sonuc


def haber_karari(nb, sym, yon):
    """Coin hakkinda en az 2 baslik ve belirgin ters hava varsa yeni islemi engeller."""
    c = (nb or {}).get("coin", {}).get(sym)
    if not c or c["n"] < 2: return True, None
    if yon > 0 and c["skor"] <= -0.4: return False, f"Haberler olumsuz ({c['n']} başlık, skor {c['skor']:+.2f}), alım ertelendi"
    if yon < 0 and c["skor"] >= 0.4: return False, f"Haberler olumlu ({c['n']} başlık, skor {c['skor']:+.2f}), satış ertelendi"
    return True, f"Haber havası: {c['n']} başlık, skor {c['skor']:+.2f}"
