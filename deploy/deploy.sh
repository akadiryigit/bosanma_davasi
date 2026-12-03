#!/usr/bin/env bash
# Upload code + case data to the server and (re)start the app. Run from WSL in the project folder:
#
#   deploy/deploy.sh <server-ip> [ssh-key]          e.g. deploy/deploy.sh 141.147.1.2 ~/.ssh/oracle_dava
#
# The site is then served at https://<server-ip with dashes>.sslip.io (free HTTPS, no domain needed),
# unless DOMAIN is already set in the server's .env.
set -euo pipefail

IP="${1:?usage: deploy/deploy.sh <server-ip> [ssh-key]}"
KEY="${2:-$HOME/.ssh/oracle_dava}"
REMOTE="ubuntu@$IP"
DIR="bosanma-davasi"
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new)
RSYNC=(rsync -az --info=progress2 -e "ssh -i $KEY -o StrictHostKeyChecking=accept-new")

cd "$(dirname "$0")/.."

echo "== Code"
"${RSYNC[@]}" --delete \
    --exclude veri/ --exclude .env --exclude .venv/ --exclude .git/ --exclude .vscode/ \
    --exclude __pycache__/ --exclude .pytest_cache/ --exclude .ruff_cache/ --exclude tests/ \
    ./ "$REMOTE:$DIR/"

echo "== Case data (first run uploads ~5 GB; later runs only send changes)"
# The database is copied with SQLite's backup API so a running local server can't corrupt the copy
.venv/bin/python - <<'EOF'
import sqlite3
src = sqlite3.connect("veri/dava.db"); dst = sqlite3.connect("/tmp/dava-deploy.db")
src.backup(dst); dst.close(); src.close()
EOF
# onizleme/ holds video previews the server regenerates on demand
"${RSYNC[@]}" --exclude dava.db --exclude 'dava.db-*' --exclude onizleme/ veri/ "$REMOTE:$DIR/veri/"
if "${SSH[@]}" "$REMOTE" "test -f $DIR/veri/dava.db"; then
    echo "   server already has a database: not overwritten (it holds the server's users and conversations)"
else
    "${RSYNC[@]}" /tmp/dava-deploy.db "$REMOTE:$DIR/veri/dava.db"
fi
rm -f /tmp/dava-deploy.db

echo "== Settings (.env)"
if ! "${SSH[@]}" "$REMOTE" "test -f $DIR/.env"; then
    DOMAIN="${IP//./-}.sslip.io"
    # local .env without the obsolete Anthropic key, with production values
    grep -vE '^(ANTHROPIC_API_KEY|COOKIE_SECURE|DOMAIN)=' .env > /tmp/dava-env
    printf 'COOKIE_SECURE=true\nDOMAIN=%s\n' "$DOMAIN" >> /tmp/dava-env
    "${RSYNC[@]}" /tmp/dava-env "$REMOTE:$DIR/.env"
    rm -f /tmp/dava-env
    "${SSH[@]}" "$REMOTE" "chmod 600 $DIR/.env"
fi
DOMAIN=$("${SSH[@]}" "$REMOTE" "grep '^DOMAIN=' $DIR/.env | tail -1 | cut -d= -f2")  # last one wins, as in docker compose

echo "== Build and start"
"${SSH[@]}" "$REMOTE" "cd $DIR && docker compose up -d --build && docker compose ps"

echo "== Index new or changed evidence on the server"
"${SSH[@]}" "$REMOTE" "cd $DIR && docker compose exec -T app python -m dava.ingest | tail -3"

echo "== Check https://$DOMAIN"
for _ in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/giris" || true)
    [ "$code" = "200" ] && break
    sleep 5
done
echo "   /giris -> HTTP $code"
echo
echo "Create logins (asks for a password):"
echo "   ssh -t -i $KEY $REMOTE 'cd $DIR && docker compose exec app python -m dava.users add avukat'"
