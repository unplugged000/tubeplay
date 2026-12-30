#!/bin/bash
# Install tubeplay for this user. It runs from this folder.
#
# With sudo, it installs only the administrator helper, the rule that lets this
# user run the helper's session commands without a password, and the TV guard.
# Run it again after an update. ./uninstall.sh removes everything.

set -euo pipefail
cd "$(dirname "$0")"

HELPER=/usr/local/libexec/tubeplay-helper
SUDOERS=/etc/sudoers.d/tubeplay
UNIT=/etc/systemd/system/tubeplay-guard.service
APPS=${XDG_DATA_HOME:-$HOME/.local/share}/applications
DESKTOP=$APPS/io.github.unplugged000.tubeplay.desktop
OLD_DESKTOP=$APPS/io.github.tubeplay.desktop

if [ "$(id -u)" = 0 ]; then
    echo "Run this as your own user. It asks for your password when it needs it."
    exit 1
fi

packages=()
need() { command -v "$1" >/dev/null || packages+=("$2"); }
need retroarch retroarch
need gcc gcc
need make make
need pkg-config pkg-config
need wayland-scanner libwayland-bin
need pw-dump pipewire-bin
need wpctl wireplumber
[ -e /usr/include/wayland-client.h ] || packages+=(libwayland-dev)
[ -e /usr/include/vulkan/vk_layer.h ] || packages+=(libvulkan-dev)
[ -e /usr/include/xf86drm.h ] || packages+=(libdrm-dev)
# For recomps: their private screen, and Mesa, which some draw with. See docs/adr/0008.
need Xvfb xvfb
[ -e /usr/include/X11/Xlib.h ] || packages+=(libx11-dev)
[ -e /usr/include/X11/extensions/XShm.h ] || packages+=(libxext-dev)
[ -e /usr/include/X11/extensions/XTest.h ] || packages+=(libxtst-dev)
[ -e /usr/include/X11/extensions/Xrandr.h ] || packages+=(libxrandr-dev)
[ -e /usr/lib/x86_64-linux-gnu/libGLX_mesa.so.0 ] || packages+=(libglx-mesa0)
pkg-config --exists wayland-protocols 2>/dev/null || packages+=(wayland-protocols)
/usr/bin/python3 -c 'import ctypes; ctypes.CDLL("libSDL3.so.0")' 2>/dev/null || packages+=(libsdl3-0)
/usr/bin/python3 -c 'import gi; gi.require_version("Adw", "1"); from gi.repository import Adw' \
    2>/dev/null || packages+=(python3-gi gir1.2-adw-1)
if [ ${#packages[@]} -gt 0 ]; then
    echo "Install these first, then run this again:"
    echo "  sudo apt install ${packages[*]}"
    exit 1
fi

echo "Building the native parts"
make -s

# Detect candidate video outputs (likeliest first: HDMI on NVIDIA).
mapfile -t outputs < <(/usr/bin/python3 -c '
from pathlib import Path
from tubeplay.crt.connectors import connectors
for c in connectors():
    status = "unknown"
    for p in sorted(Path("/sys/class/drm").glob(f"card*-{c.name}/status")):
        try:
            status = p.read_text().strip()
            break
        except OSError:
            pass
    print(f"{c.pci}\t{c.name}\t{c.label}\t{status}")
')
if [ ${#outputs[@]} -eq 0 ]; then
    echo "No video output found for the TV."
    exit 1
fi

if [ -e /etc/tubeplay/output.json ]; then
    echo "Keeping the TV output that is already configured"
    configure=no
else
    echo
    echo "Detected video outputs:"
    for i in "${!outputs[@]}"; do
        IFS=$'\t' read -r c_pci c_name c_label c_status <<<"${outputs[$i]}"
        printf "  %d) %s [%s] (%s)\n" $((i + 1)) "$c_label" "$c_pci" "$c_status"
    done
    if [ ${#outputs[@]} -eq 1 ]; then
        choice=1
    else
        read -r -p "Choose the TV output [1]: " choice
        choice=${choice:-1}
        if ! [[ "$choice" =~ ^[0-9]+$ ]] || [ "$choice" -lt 1 ] || [ "$choice" -gt ${#outputs[@]} ]; then
            echo "Invalid choice."
            exit 1
        fi
    fi
    IFS=$'\t' read -r pci connector _ _ <<<"${outputs[$((choice - 1))]}"
    echo
    echo "The TV output will be $connector on the card at $pci."
    echo "The TV guard keeps it switched off outside sessions, so an ordinary"
    echo "monitor on that port stays dark until you turn the guard off in tubeplay."
    read -r -p "Go on? [y/N] " answer
    [ "$answer" = y ] || [ "$answer" = Y ] || exit 1
    configure=yes
fi

echo "Installing the administrator helper (needs your password)"
sudo install -D -m 755 -o root -g root tubeplay/crt/helper.py "$HELPER"

user=$(id -un)
rule=$(mktemp)
trap 'rm -f "$rule"' EXIT
cat >"$rule" <<EOF
# tubeplay: the session commands of its helper. Choosing the output is not here.
$user ALL=(root) NOPASSWD: $HELPER load, $HELPER unload, $HELPER status, $HELPER guard on, $HELPER guard off
EOF
sudo visudo -cqf "$rule"
sudo install -m 440 -o root -g root "$rule" "$SUDOERS"

sudo tee "$UNIT" >/dev/null <<EOF
[Unit]
Description=Keep the CRT TV output off until tubeplay needs it
Before=display-manager.service

[Service]
Type=oneshot
ExecStart=$HELPER boot

[Install]
WantedBy=graphical.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --quiet tubeplay-guard.service

if [ "$configure" = yes ]; then
    sudo "$HELPER" configure "$pci" "$connector" on >/dev/null
fi

mkdir -p "$(dirname "$DESKTOP")"
rm -f "$OLD_DESKTOP"
cat >"$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=tubeplay
Comment=Play classic games on the CRT TV
Exec=/usr/bin/python3 -m tubeplay
Path=$PWD
Icon=input-gaming
Categories=Game;Emulator;
EOF

echo
echo "Done. Open tubeplay from the application list, or run: /usr/bin/python3 -m tubeplay"
echo "Before you connect the TV, check the signal: see step 2 under Install in README.md."
