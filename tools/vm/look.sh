#!/bin/sh
# Prints the state of the test machine's desktop, to find out why a test fails.
uname -r
for output in /sys/class/drm/card*-*; do
    echo "$output: $(cat "$output/status"), $(sort -u "$output/modes" | wc -l) modes"
done
systemctl status gnome --no-pager --lines=0
journalctl _COMM=gnome-shell --boot --no-pager --lines=25
gdbus call --session --dest org.gnome.Mutter.DisplayConfig \
    --object-path /org/gnome/Mutter/DisplayConfig \
    --method org.gnome.Mutter.DisplayConfig.GetCurrentState | cut -c1-700
