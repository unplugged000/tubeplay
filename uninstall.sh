#!/bin/bash
# Remove what install.sh added. The Library, settings and saves stay.

set -euo pipefail

HELPER=/usr/local/libexec/tubeplay-helper
APPS=${XDG_DATA_HOME:-$HOME/.local/share}/applications
DESKTOP=$APPS/io.github.unplugged000.tubeplay.desktop
OLD_DESKTOP=$APPS/io.github.tubeplay.desktop

if [ -x "$HELPER" ]; then
    # Free the port first: afterwards an ordinary monitor works on it again.
    sudo "$HELPER" guard off >/dev/null || echo "The output could not be reset. Restart to reset it."
fi
sudo systemctl disable --quiet tubeplay-guard.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/tubeplay-guard.service /etc/sudoers.d/tubeplay "$HELPER" \
    /etc/tubeplay/output.json
sudo rmdir /etc/tubeplay 2>/dev/null || true
sudo systemctl daemon-reload
rm -f "$DESKTOP" "$OLD_DESKTOP"
echo "Removed. Settings are in ~/.config/tubeplay, cores in ~/.local/share/tubeplay."
