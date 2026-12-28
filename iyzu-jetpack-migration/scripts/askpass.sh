#!/bin/sh
# SUDO_ASKPASS helper for iyzu-jetpack-migration (rootfs_install.py apply/rollback).
# sudo runs this and reads the password from its stdout; the password goes from the user's desktop
# dialog straight to sudo. It is never seen by Claude, written to a log, or stored.
T="${ECON_ASKPASS_TITLE:-sudo: IYZU_JetPack_Migration rootfs install}"
if command -v zenity >/dev/null 2>&1; then exec zenity --password --title="$T"; fi
if command -v kdialog >/dev/null 2>&1; then exec kdialog --title "$T" --password "$T"; fi
for a in ssh-askpass /usr/lib/ssh/ssh-askpass /usr/libexec/openssh/ssh-askpass /usr/bin/ssh-askpass; do
  if command -v "$a" >/dev/null 2>&1 || [ -x "$a" ]; then exec "$a" "$T"; fi
done
echo "no graphical askpass helper (zenity/kdialog/ssh-askpass) available" >&2
exit 1
