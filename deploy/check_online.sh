#!/usr/bin/env bash
# Check the deployed site from the outside: HTTPS, redirects, login protection, closed ports, headers.
#
#   deploy/check_online.sh <domain> [server-ip]      e.g. deploy/check_online.sh 141-147-1-2.sslip.io 141.147.1.2
#   INSECURE_LOCAL=1 deploy/check_online.sh localhost:8000    (self-test against a local http server; TLS checks skipped)
set -uo pipefail

DOMAIN="${1:?usage: deploy/check_online.sh <domain> [server-ip]}"
IP="${2:-}"
pass=0; fail=0
ok()  { echo "PASS $*"; pass=$((pass + 1)); }
bad() { echo "FAIL $*"; fail=$((fail + 1)); }
code() { curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$@"; }

if [ -n "${INSECURE_LOCAL:-}" ]; then
    BASE="http://$DOMAIN"
else
    BASE="https://$DOMAIN"
    # 1. valid certificate (curl verifies it unless -k is given)
    if curl -s -o /dev/null --max-time 20 "$BASE/giris"; then ok "HTTPS certificate is valid"; else bad "HTTPS certificate invalid or site unreachable"; fi
    # 2. plain HTTP redirects to HTTPS
    loc=$(curl -s -o /dev/null -w '%{redirect_url}' --max-time 20 "http://$DOMAIN/giris")
    [[ "$loc" == https://* ]] && ok "HTTP redirects to HTTPS" || bad "HTTP does not redirect to HTTPS ($loc)"
    # 3. security headers from Caddy
    headers=$(curl -s -D - -o /dev/null --max-time 20 "$BASE/giris" | tr -d '\r')
    grep -qi '^strict-transport-security:' <<<"$headers" && ok "HSTS header" || bad "HSTS header missing"
    grep -qi '^x-robots-tag: noindex' <<<"$headers" && ok "noindex header (not listed by search engines)" || bad "X-Robots-Tag missing"
fi

# 4. login page is public, everything else needs a login
[ "$(code "$BASE/giris")" = "200" ] && ok "login page loads" || bad "login page does not load"
[ "$(code "$BASE/")" = "307" ] && ok "start page redirects to login" || bad "start page not protected ($(code "$BASE/"))"
for path in /api/sohbetler /api/belgeler /api/yazisma /api/rehber /api/izleme/izler /dosya/belge/1 /dosya/oynat/1 \
            /dosya/medya/00000380-PHOTO-2022-05-11-09-37-12.jpg; do
    c=$(code "$BASE$path")
    [ "$c" = "401" ] && ok "login required: $path" || bad "$path answered $c without login"
done
# 5. wrong password is rejected
loc=$(curl -s -o /dev/null -w '%{redirect_url}' --max-time 20 -d "name=abdulkadir&password=yanlis-sifre-123" "$BASE/giris")
[[ "$loc" == *"hata=1"* ]] && ok "wrong password rejected" || bad "wrong password not rejected ($loc)"
# 6. no API docs exposed
[ "$(code "$BASE/docs")" = "404" ] && [ "$(code "$BASE/openapi.json")" = "404" ] && ok "no API documentation exposed" || bad "API docs reachable"

# 7. only 22/80/443 reachable on the server
if [ -n "$IP" ]; then
    for port in 8000 3306 5432 6379 2375; do
        if timeout 5 bash -c "</dev/tcp/$IP/$port" 2>/dev/null; then bad "port $port is open"; else ok "port $port closed"; fi
    done
fi

echo
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
