#!/bin/sh
# Install systemd service + timer on pi to keep WozzySalmon/decomp-hub updated.
# Checks every 15 minutes; exits immediately (no commit/push) when nothing changed.
set -e
REPO=$(cd "$(dirname "$0")/.." && pwd)

cat > /etc/systemd/system/decomp-hub-publish.service <<EOF
[Unit]
Description=Build and publish WozzySalmon Decomp Hub to GitHub Pages
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=HOME=/root
WorkingDirectory=$REPO
Nice=19
ExecStart=/usr/bin/python3 $REPO/scripts/publish.py
EOF

cat > /etc/systemd/system/decomp-hub-publish.timer <<EOF
[Unit]
Description=Check and publish WozzySalmon Decomp Hub every 15 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=15min
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now decomp-hub-publish.timer
systemctl start decomp-hub-publish.service
echo "Installed decomp-hub-publish.timer (runs every 15 min; skips push when unchanged)."
