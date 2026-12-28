# Stage 19: Post-flash hardware validation (on the kit)

Compilation results never substitute for these. For every item record: command, relevant output,
status **PASS / FAIL / UNTESTED**. Use names discovered in the run (module names, firmware names,
I2C buses/addresses, overlay name, modes from the DT) — the examples below are placeholders.

| # | Area | Commands (on target) | Pass criteria |
|---|---|---|---|
| 1 | L4T + kernel | `cat /etc/nv_tegra_release; uname -r` | target L4T; `uname -r` == module vermagic |
| 2 | Module loading | `lsmod \| grep -E '<driver>\|<changed OOT modules>'`; `modinfo -F filename <driver>`; `dmesg \| grep -iE 'disagrees\|Unknown symbol\|taint'` | loaded from the deployed path; no symbol/CRC errors; taint explained (unsigned) |
| 3 | Dependencies | `modprobe --show-depends <driver>`; `modinfo -F depends <driver>` | resolved, the ported OOT modules (not stale copies) |
| 4 | Firmware | `ls -l /lib/firmware/<fw>; sha256sum /lib/firmware/<fw>`; `dmesg \| grep -iE 'firmware\|mcu'` | checksum == manifest; load/version messages, no -ENOENT |
| 5 | I2C detection | `i2cdetect -l`; `i2cdetect -y -r <bus>` on each camera bus/mux channel | sensor/MCU/expander addresses present (`UU` when bound) |
| 6 | Overlay active | `ls /proc/device-tree/<camera node path>` + `status`; DEFAULT label in `/boot/extlinux/extlinux.conf` has OVERLAYS **and** FDT; `sudo /opt/nvidia/jetson-io/config-by-hardware.py -l` lists the overlay under the right header | camera nodes present, `okay` (an OVERLAYS line alone is not proof: check the live DT) |
| 7 | Media topology | `media-ctl -p -d /dev/media0`; `v4l2-ctl --list-devices` | sensor entity → CSI → VI links as in the DT graph |
| 8 | CSI/VI config | `v4l2-ctl -d /dev/videoN --all`; DT `num_lanes`, `tegra_sinterface`; `dmesg` during stream | lane count/port as configured; no PHY/CRC/uncorr_err floods |
| 9 | RAW/ISP (Argus) | `systemctl status nvargus-daemon`; `gst-launch-1.0 nvarguscamerasrc sensor-id=0 num-buffers=300 ! fakesink`; vendor app rebuilt for the target | frames delivered at the expected rate; requires target-compatible ISP libraries (BLOCKED otherwise) |
| 10 | YUV (V4L2) | `v4l2-ctl -d /dev/videoN --set-fmt-video=width=W,height=H,pixelformat=UYVY --stream-mmap --stream-count=300` | frames delivered |
| 11 | Resolution + FPS | per DT mode: `--list-formats-ext`, stream and measure (`--stream-count` + timing / Argus fps) | matches the mode table |
| 12 | Repeated streaming | 20+ start/stop cycles; 30+ min run; `rmmod`/`modprobe` cycle where supported | no hangs, leaks or errors |
| 13 | Logs + errors | `dmesg -T > hw_dmesg.txt`; `journalctl -b -u nvargus-daemon` | no new errors vs stock boot |

Only components that were deployed are tested; BLOCKED components (e.g. incompatible ISP libraries)
make the dependent checks (Argus ISP output, ISP tuning) BLOCKED, not FAIL or PASS. Report hardware
results in their own section, separate from build results.

**On any FAIL:** debug top-down (hardware → I2C → probe → stream-on → capture → frame rate) with
`references/10-hw-debugging.md` (symptom table at the end); record each step in the report.
