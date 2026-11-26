#!/bin/zsh
cd -- "${0:A:h}" || exit 1
PORT=8765
while lsof -iTCP:"$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; do
  PORT=$((PORT + 1))
done
echo "正在使用端口 $PORT 启动 QuantLab..."
/usr/bin/python3 app/server.py --port "$PORT"
