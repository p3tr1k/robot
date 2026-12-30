#!/usr/bin/env bash
set -euo pipefail

ROBOT_HOST="${ROBOT_HOST:-robot@192.168.0.225}"
ROBOT_DIR="${ROBOT_DIR:-/home/robot/robot}"

echo "[1/4] Spúšťam lokálne testy (pytest)..."
uv run pytest -v

echo "[2/4] Kontrolujem čistý git stav a vetvu main..."
if [ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]; then
    echo "Chyba: nasadzovať sa dá len z vetvy main." >&2
    exit 1
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "Chyba: v repozitári sú necommitnuté zmeny." >&2
    exit 1
fi

echo "[3/4] Pushujem main na GitHub..."
git push origin main

echo "[4/4] Nasadzujem na Raspberry Pi ($ROBOT_HOST:$ROBOT_DIR)..."
ssh -o BatchMode=yes -o ConnectTimeout=8 "$ROBOT_HOST" bash -s -- "$ROBOT_DIR" <<'EOF'
set -euo pipefail
ROBOT_DIR="$1"
cd "$ROBOT_DIR"

if ! git diff --quiet || ! git diff --cached --quiet; then
    echo "Chyba: na Raspberry Pi sú lokálne necommitnuté zmeny v sledovaných súboroch!" >&2
    git status -s >&2
    exit 1
fi

git pull --ff-only origin main

if [ ! -f .venv/pyvenv.cfg ] || ! grep -q "include-system-site-packages = true" .venv/pyvenv.cfg; then
    /home/robot/.local/bin/uv venv --system-site-packages .venv
fi
/home/robot/.local/bin/uv pip install --python .venv/bin/python -r pyproject.toml --extra rpi

sudo systemctl restart robot-web.service
systemctl is-active --quiet robot-web.service

for i in $(seq 1 15); do
    if curl -sf --max-time 2 http://127.0.0.1:5000/distance >/dev/null && \
       curl -sf --max-time 2 http://127.0.0.1:5000/faces/status >/dev/null; then
        echo "Deploy OK ($(git rev-parse --short HEAD))."
        exit 0
    fi
    sleep 1
done

echo "Chyba: healthcheck po reštarte robot-web.service zlyhal." >&2
exit 1
EOF
