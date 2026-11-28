# Sinyal Ofisi

100 dolarlık **sahte** bakiyeyle 3x kaldıraçlı demo işlem yapan sinyal botu ve onu izlemek için 3B ofis sayfası.
Gerçek işlem açmaz, API anahtarı kullanmaz. Yatırım tavsiyesi değildir.

Kurulum (Ubuntu, root):

```bash
curl -fsSL https://raw.githubusercontent.com/simsekhmza/sinyal-ofisi/main/install.sh | bash
```

- `demo.py`: her dakika fiyat kontrolü, her saat sinyal ve öğrenme. Durumu `web/state.json` dosyasına yazar.
- `bot.py`: sinyal kuralları (trend, MACD, RSI, Bollinger, hacim).
- `web/index.html`: 3B ofis, `http://SUNUCU:8090`.
- Servisler: `sinyal-ofisi-bot`, `sinyal-ofisi-web`. Kaldırmak için: `systemctl disable --now sinyal-ofisi-bot sinyal-ofisi-web && rm -rf /opt/sinyal-ofisi /etc/systemd/system/sinyal-ofisi-*.service`
