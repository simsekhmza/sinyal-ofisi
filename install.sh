#!/usr/bin/env bash
# Sinyal Ofisi kurulumu: demo trader (sahte para, 3x) + 3B takip sayfasi (port 8090).
# Her sey /opt/sinyal-ofisi altina ve "sinyal-ofisi-*" adli kendi servislerine kurulur.
# Sunucudaki diger dosya, servis ve ayarlara dokunmaz.
set -euo pipefail
DIR=/opt/sinyal-ofisi
PORT=8090
RAW="${RAW:-https://raw.githubusercontent.com/simsekhmza/sinyal-ofisi/main}"

[ "$(id -u)" = 0 ] || { echo "Lutfen root olarak calistirin (sudo)."; exit 1; }
if ss -ltn | grep -q ":$PORT " && ! systemctl is-active --quiet sinyal-ofisi-web; then
  echo "Port $PORT baska bir program tarafindan kullaniliyor. Hicbir sey degistirilmedi."; exit 1
fi

python3 -c "import ensurepip, venv" 2>/dev/null || { apt-get update -qq && apt-get install -y -qq python3-venv; }
id sinyal >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin sinyal

mkdir -p "$DIR/web" "$DIR/data"
for f in bot.py demo.py ml.py haber.py backtest.py web/index.html; do curl -fsSL "$RAW/$f" -o "$DIR/$f"; done
[ -d "$DIR/venv" ] || python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -q --upgrade pip
"$DIR/venv/bin/pip" install -q pandas numpy requests lightgbm
ldconfig -p | grep -q libgomp || { apt-get update -qq && apt-get install -y -qq libgomp1; }
chown -R sinyal:sinyal "$DIR"

cat > /etc/systemd/system/sinyal-ofisi-bot.service <<UNIT
[Unit]
Description=Sinyal Ofisi demo trader v2 (sahte para, 3 robot)
After=network-online.target
Wants=network-online.target
[Service]
User=sinyal
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python -u $DIR/demo.py
Restart=always
RestartSec=30
[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/sinyal-ofisi-web.service <<UNIT
[Unit]
Description=Sinyal Ofisi 3B sayfa (port $PORT)
After=network.target
[Service]
User=sinyal
ExecStart=/usr/bin/python3 -m http.server $PORT --bind 0.0.0.0 --directory $DIR/web
Restart=always
[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now sinyal-ofisi-bot sinyal-ofisi-web
systemctl restart sinyal-ofisi-bot sinyal-ofisi-web
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then ufw allow $PORT/tcp >/dev/null; fi

sleep 20
IP=$(curl -fsS -4 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')
echo
echo "Kurulum tamam."
systemctl --no-pager --lines=0 status sinyal-ofisi-bot sinyal-ofisi-web | grep -E "●|Active:"
echo "3B sayfa: http://$IP:$PORT"
