#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

if [[ "$(uname -m)" != "aarch64" && "$(uname -m)" != "arm64" ]]; then
  echo "This deployment expects an OCI Ampere ARM VM." >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  echo "Docker Engine and the Docker Compose plugin must be installed first." >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running or this user cannot access it." >&2
  exit 1
fi

public_ip="$(curl --noproxy '*' -fsS --connect-timeout 2 --max-time 5 -H 'Authorization: Bearer Oracle' \
  http://169.254.169.254/opc/v2/vnics/ |
  python3 -c 'import json,sys; print(next((v["publicIp"] for v in json.load(sys.stdin) if v.get("publicIp")), ""))')"
if [[ -z "$public_ip" ]]; then
  echo "Could not detect a public IPv4 address. Assign one to this OCI instance and retry." >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

python3 - "$public_ip" <<'PY'
import os
import re
import secrets
import sys
from pathlib import Path

env_file = Path(".env")
lines = env_file.read_text(encoding="utf-8").splitlines()
public_ip = sys.argv[1]

def set_value(key: str, value: str, replace: bool = True) -> None:
    global lines
    pattern = re.compile(rf"^\s*#?\s*{re.escape(key)}=")
    for index, line in enumerate(lines):
        if pattern.match(line):
            current = line.split("=", 1)[1] if "=" in line else ""
            if replace or not current:
                lines[index] = f"{key}={value}"
            return
    lines.append(f"{key}={value}")

set_value("APP_DOMAIN", f"{public_ip}.sslip.io", replace=False)
set_value("APP_BIND", "127.0.0.1")
set_value("COOKIE_SECURE", "true")
set_value("POSTGRES_PASSWORD", secrets.token_urlsafe(48), replace=False)
set_value("JWT_SECRET", secrets.token_urlsafe(48), replace=False)
set_value("ADMIN_TOKEN", secrets.token_urlsafe(48), replace=False)

for index, line in enumerate(lines):
    if line.startswith("POSTGRES_PASSWORD=change-me-") or line.startswith("JWT_SECRET=change-me-"):
        key = line.split("=", 1)[0]
        lines[index] = f"{key}={secrets.token_urlsafe(48)}"

env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.chmod(env_file, 0o600)
PY

compose=(docker compose -f docker-compose.yml -f docker-compose.oci.yml)
"${compose[@]}" config --quiet
"${compose[@]}" up -d --build

domain="$(sed -n 's/^APP_DOMAIN=//p' .env | tail -n 1)"
echo
echo "Deployment started. Public URL: https://${domain}"
echo "Check status with: docker compose -f docker-compose.yml -f docker-compose.oci.yml ps"
echo "The first image build and HTTPS certificate setup can take several minutes."
