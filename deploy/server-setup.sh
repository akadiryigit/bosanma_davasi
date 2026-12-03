#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu 24.04 server (Oracle Cloud, ARM or x86).
# Run on the server:  bash server-setup.sh      (safe to run again)
set -euo pipefail

echo "== Docker"
if ! command -v docker >/dev/null; then
    curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER"

echo "== Firewall: open HTTP/HTTPS"
# Oracle's Ubuntu images ship iptables rules that reject everything except SSH,
# in addition to the cloud "security list". Allow 80/443 before the REJECT rule.
for port in 80 443; do
    if ! sudo iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
        reject=$(sudo iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" {print $1; exit}')
        if [ -n "$reject" ]; then
            sudo iptables -I INPUT "$reject" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
        else
            sudo iptables -A INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT
        fi
    fi
done
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq iptables-persistent >/dev/null
sudo netfilter-persistent save >/dev/null

echo "== Automatic security updates"
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq unattended-upgrades >/dev/null

echo "== App folder"
mkdir -p "$HOME/bosanma-davasi/veri"

echo "Done. Log out and back in once so the docker group applies."
