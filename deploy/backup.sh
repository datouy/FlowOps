#!/usr/bin/env bash
# 云策 YunCe 数据备份：业务数据与敏感账号状态分开归档
#
# Docker 方案（默认，在 deploy/ 目录下跑）：
#   bash backup.sh
# 裸机方案：
#   DATA_DIR=/opt/yunce/app ENV_FILE=/opt/yunce/app/.env bash backup.sh
#
# crontab 示例（每天 03:20）：
#   20 3 * * * cd /root/flowOps/deploy && bash backup.sh >> /var/log/yunce-backup.log 2>&1

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

DATA_DIR="${DATA_DIR:-./data}"
OUT_DIR="${OUT_DIR:-./backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
GPG_RECIPIENT="${GPG_RECIPIENT:-}"

[[ -d "$DATA_DIR" ]] || { echo "[ERROR] 数据目录不存在：$DATA_DIR" >&2; exit 1; }
[[ -d "$DATA_DIR/db" ]] || { echo "[ERROR] 数据库目录不存在：$DATA_DIR/db" >&2; exit 1; }

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"
DATA_TARGET="$OUT_DIR/yunce-data-$STAMP.tar.gz"
SECRET_TARGET="$OUT_DIR/yunce-secrets-$STAMP.tar.gz"

# SQLite 用 WAL 模式，直接拷 .db 可能拿到半截事务；
# 先让容器里的进程落盘（有 docker 就顺便 checkpoint），再打包。
if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx yunce; then
  docker exec yunce python - <<'PY' || true
import sqlite3, glob, os
for path in glob.glob('/app/db/*.db'):
    try:
        with sqlite3.connect(path) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    except Exception as exc:
        print('skip', path, exc)
PY
fi

# 业务数据包不包含账号目录、环境变量或自动生成的主密钥。
# 这样即使数据包泄露，也不能直接解开 cookiesFile 中的凭据密文。
DATA_FILES=(db)
[[ -d "$DATA_DIR/videoFile" ]] && DATA_FILES+=(videoFile)
[[ -d "$DATA_DIR/uploadFile" ]] && DATA_FILES+=(uploadFile)
[[ -d "$DATA_DIR/dm_media" ]] && DATA_FILES+=(dm_media)

tar -C "$DATA_DIR" -czf "$DATA_TARGET" \
  --exclude='.master_key' \
  --exclude='*/.master_key' \
  "${DATA_FILES[@]}"
chmod 600 "$DATA_TARGET"

echo "已生成业务数据包：$DATA_TARGET（$(du -h "$DATA_TARGET" | cut -f1)）"

# 平台凭据、浏览器 Profile 和指纹单独成包。建议设置 GPG_RECIPIENT，
# 让敏感包直接加密；未设置时仍会生成 0600 文件并打印警告。
SECRET_FILES=()
[[ -d "$DATA_DIR/cookiesFile" ]] && SECRET_FILES+=(cookiesFile)
[[ -d "$DATA_DIR/cookies" ]] && SECRET_FILES+=(cookies)
# The official Douyin CLI stores its OAuth client secret and access token here.
[[ -d "$DATA_DIR/douyin-cli" ]] && SECRET_FILES+=(douyin-cli)
if ((${#SECRET_FILES[@]})); then
  tar -C "$DATA_DIR" -czf "$SECRET_TARGET" "${SECRET_FILES[@]}"
  chmod 600 "$SECRET_TARGET"
  if [[ -n "$GPG_RECIPIENT" ]]; then
    command -v gpg >/dev/null 2>&1 || { echo "[ERROR] 设置了 GPG_RECIPIENT，但系统没有 gpg" >&2; exit 1; }
    if ! gpg --batch --yes --encrypt --recipient "$GPG_RECIPIENT" "$SECRET_TARGET"; then
      rm -f "$SECRET_TARGET" "$SECRET_TARGET.gpg"
      echo "[ERROR] 账号包加密失败，已删除明文临时包" >&2
      exit 1
    fi
    rm -f "$SECRET_TARGET"
    SECRET_TARGET="$SECRET_TARGET.gpg"
    chmod 600 "$SECRET_TARGET"
    echo "已生成加密账号包：$SECRET_TARGET"
  else
    echo "[WARNING] 账号包未加密：$SECRET_TARGET" >&2
    echo "[WARNING] 请把它存放在与业务数据包不同的受控介质，或设置 GPG_RECIPIENT。" >&2
  fi
fi

echo "[INFO] .env.deploy 与 db/.master_key 未写入任何备份包；" >&2
echo "[INFO] 请把它们单独存入密钥保险库，并按灾难恢复流程保管。" >&2

VERIFY_BACKUP="${VERIFY_BACKUP:-1}"
if [[ "$VERIFY_BACKUP" != "0" && -f ./restore_verify.py ]] && command -v python3 >/dev/null 2>&1; then
  echo "正在验证业务数据包可恢复性..."
  python3 ./restore_verify.py "$DATA_TARGET"
fi

find "$OUT_DIR" \( -name 'yunce-data-*.tar.gz' -o -name 'yunce-secrets-*.tar.gz*' \) \
  -type f -mtime "+$KEEP_DAYS" -print -delete \
  | sed 's/^/已清理过期备份：/'

# 恢复方法（先停服务，再解包，再起服务；覆盖前务必手工留一份）：
#   docker compose stop yunce
#   tar -xzf backups/yunce-data-YYYYmmdd-HHMMSS.tar.gz -C ./  # 业务数据
#   tar -xzf backups/yunce-secrets-YYYYmmdd-HHMMSS.tar.gz -C ./ # 账号状态
#   # 另行从密钥保险库恢复 .env.deploy 与 db/.master_key
#   docker compose start yunce
