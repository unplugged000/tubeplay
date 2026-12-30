#!/bin/sh
# Runs once inside the new test machine, from the folder it was copied to.
set -e
cd "$(dirname "$0")"

sudo install -m 644 gnome.service /etc/systemd/system/gnome.service
sudo systemctl enable --quiet gnome.service
sudo systemctl set-default --quiet graphical.target
# Nothing may change the machine while a test runs.
sudo systemctl mask --quiet apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service \
    systemd-networkd-wait-online.service
sudo touch /etc/cloud/cloud-init.disabled
sudo sed -i 's/^#*Storage=.*/Storage=persistent/' /etc/systemd/journald.conf
dpkg-query -W libmutter-18-0 gnome-shell
