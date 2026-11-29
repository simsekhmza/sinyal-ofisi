# Sinyal Ofisi

26 varlıkta (BTC, ETH, XRP, INJ, altın, gümüş ve Binance'te işlem gören, piyasa değeri en yüksek 20 coin) üç robotun (1x, 3x, 5x) her biri 100 dolarlık **sahte** bakiyeyle yarışır. Piyasa havasına göre (ADX ile trend / yatay) farklı strateji kullanır. 3B ofis sayfasında yarış, karne ve BTC al-tut karşılaştırması izlenir.
Gerçek işlem açmaz, API anahtarı kullanmaz. Yatırım tavsiyesi değildir.

Kurulum ve güncelleme (Ubuntu, root; aynı komut ikisi için de):

```bash
curl -fsSL https://raw.githubusercontent.com/simsekhmza/sinyal-ofisi/main/install.sh | bash
```

- `demo.py`: her dakika fiyat kontrolü, her saat sinyal ve öğrenme. Durumu `web/state.json` dosyasına yazar.
- `bot.py`: sinyal kuralları (trend, MACD, RSI, Bollinger, hacim).
- `ml.py`: LightGBM modeli (eğitim robotun dakikalık kontrollerini durdurmadan arka planda çalışır). 26 coinin 2 yıllık saatlik mumu, funding oranı, alıcı baskısı ve (kayıt biriktikçe) emir defteri dengesiyle her gün yeniden eğitilir; hedef ücreti karşılayan 4 saatlik büyük hareket; son 30 gün dürüst test. Emir defteri her dakika ölçülür, saatlik ortalaması `data/emir` altına yazılır.
- `backtest.py`: geçmiş veride olay tabanlı test (varsayılan 15 dakikalık mum, mum içi stop/kâr al, ücret ve kayma, BTC al-tut kıyası). Mac'te: `python backtest.py --gun 180`. Seçenekler için `python backtest.py -h`.
- `mac_egit.py`: modeli Mac'te eğitip sunucuya gönderir; `--zamanla` ile her gece otomatik. Mac 48 saat model göndermezse sunucu yine kendisi eğitir.
- `haber.py`: Korku ve Açgözlülük Endeksi, CoinDesk ve Cointelegraph başlıkları (anahtarsız).
- `web/index.html`: 3B ofis, `http://SUNUCU:8090`.
- Servisler: `sinyal-ofisi-bot`, `sinyal-ofisi-web`. Kaldırmak için: `systemctl disable --now sinyal-ofisi-bot sinyal-ofisi-web && rm -rf /opt/sinyal-ofisi /etc/systemd/system/sinyal-ofisi-*.service`
