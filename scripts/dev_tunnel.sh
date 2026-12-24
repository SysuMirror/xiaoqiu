#!/bin/bash
# 开发用 SSH 隧道（自动重连）：PG 5433 + Qdrant 6333 + Embedding 13012 + 论坛 MySQL 3506
# 3506 走隧道而非直连公网：生产安全组收口后 175.178.90.215:3506 不再可达（本地 settings 用 127.0.0.1:3506）。
while true; do
  ssh -o BatchMode=yes -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes \
      -N -L 5433:127.0.0.1:25432 -L 6333:127.0.0.1:25033 -L 13012:127.0.0.1:13035 \
      -L 3506:127.0.0.1:3506 SSE_Market
  echo "[tunnel] disconnected, retrying in 3s..."
  sleep 3
done
