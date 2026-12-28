# Stage 19b: Debugging camera bring-up failures on the kit

Use this when a check in `09-hw-validation.md` fails. Work **top-down**: hardware presence → I2C → probe →
stream-on → capture → frame rate. Never debug a later layer while an earlier one fails. Every symptom below
was seen on a real kit (see `known-cases.md`); names in `<>` are placeholders. Record each step (command,
output, conclusion) in the run report.

## 0. Kit access and tooling (do this once per boot/flash)
| Problem | Do |
|---|---|
| `REMOTE HOST IDENTIFICATION HAS CHANGED` after a flash (same 192.168.55.1, new host key) and `ssh-keygen -R` does not clear it (hashed + unhashed entries) | Use a run-local known_hosts: `ssh -o UserKnownHostsFile=<run>/hw/known_hosts_kit -o StrictHostKeyChecking=accept-new`. Write a tiny wrapper `<run>/hw/kssh` and use it for every command. Never edit the user's global known_hosts. |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` without a re-flash, while the kit reboots / is off | 192.168.55.1 may route over Wi-Fi/LAN to **another machine** when the kit's USB network (l4tbr0/usb0) is down (for example when the host's LAN or Wi-Fi subnet also contains 192.168.55.x). Never accept the new key. Check `lsusb -d 0955:` and `ip route get 192.168.55.1` (dev must carry a 192.168.55.x address). Make `kssh` refuse unless the route is the USB link. |
| Login | The default user from the flash profile (rootfs `/etc/passwd`). This is the kit's own test account, not the host user's password; never ask for or use the host sudo password. |
| `v4l2-ctl`, `i2cdetect`, `media-ctl` missing, kit has no internet | Copy arm64 `.deb`s that match the kit's Ubuntu release from the host (`dpkg -i`). Ask before any network install. |
| Commands hang (a stream that never delivers frames, an ssh to a rebooting kit) | Wrap every remote stream in `timeout 40 …`; run long ones in the background; after a reboot, wait with `until timeout 15 kssh true; do sleep 5; done`. |
| `sudo -S` output lines vanish when filtered | The `[sudo] password for …:` prompt has no newline and merges into the next line; don't `grep -v` it away, send it to stderr (`sudo -S -p ''`). |
| Need logs from before a crash/reboot | `journalctl -k -b -1` works only with a persistent journal; otherwise the previous boot's log is lost. Save `dmesg` to a file **before** any risky step. |

**Do not use `unbind`/`rmmod` on e-con sensor drivers to retry.** Their remove paths are not
hardware-tested and can reset the kit (seen with STURDeCAM31). Reboot to retry instead.

## 1. Nothing answers on the camera I2C bus
Symptoms: mux `pca954x <bus>-0070: probe failed`; MCU `Failed writing register ret = -121`, FW update
aborts; `i2cdetect -y -r <bus>` shows no device (only on-board parts such as the audio codec); no
`/dev/video*`; camera regulator GPIO `out lo`.

-121 = EREMOTEIO = NACK: **no device at that address**. When *every* adapter-board device (mux,
serializer/deserializer, MCU) NACKs on *separate* buses, the cause is physical, not software:
- adapter not seated in the camera connector / wrong connector;
- adapter external power supply off or missing;
- no camera cabled (some MCUs/deserializers stay off without one).
Check the live DT first (`ls /proc/device-tree/<path>/`, `status` = okay); if the nodes are there, ask the user to check
the hardware and power-cycle. Don't change the DT or driver for this symptom.

## 2. Mux is up, some or all sensors fail probe
- `i2cdetect -l` must list the mux channels (`i2c-<bus>-mux (chan_id N)`). **Check the bus numbers against
  hardcoded numbers in the driver** (e.g. `I2C_BUS_9` for deserializer 1) and DT strings (`devname`,
  `dev_name = "30-00xx"`). On JP7 the channels come after all SoC buses (AGX Orin: i2c-9…16).
- Per sensor: `dmesg | grep -E '<drv> <bus>-00'`. `serdes_config_init … Failed` + `ser_status=0/f0` +
  probe -5 on a **port with nothing connected is normal**. Find the working one: `Detected <sensor>`,
  `configuring … serializer successful`, `subdev … bound`.
- Firmware messages (`Previous/Current Firmware Version`, `ERASE`, `Updated Flash Addr`) mean the driver
  is flashing the camera MCU from `/lib/firmware`. That's expected on the first boot after a version change and takes about 30 s. Don't
  power off while it runs.

## 3. Probe OK, STREAMON fails / VI timeout — check the probe order first
Symptoms (all together): `/dev/videoN` exists, but at stream-on the sensor driver logs
`Failed writing register ret = -121` / `serdes_write… reg=0x2` / `mcu_stream_config … Error`, then
`tegra-camrtc-capture-vi: uncorr_err: request timed out after 2500 ms`.

The VI timeout is only the consequence; look at the **first sensor error after `Index = … width … height`**.
Writes that worked at probe and fail at stream-on mean something **reset the deserializer after this
sensor was configured**.

Check the probe order:
```
dmesg | grep -E 'Probing|Issuing CHIP reset|Detected|probe of'        # on the kit
python3 scripts/dt_probe_order.py --base <base.dtb> --dtbo <overlay.dtbo> --parent-match tca954  # on the host
```
If the node that does the deserializer chip reset (in e-con GMSL drivers usually the PHY_A / port-A node,
`serdes_config_init` → `Issuing CHIP reset for Deserializer`) probes **after** other ports of the same
deserializer, that's the bug. Cause: **fdtoverlay and UEFI apply overlay child nodes in reverse source order**;
L4T 35 shipped a full DTS (source order = probe order).
Fix: reverse the sensor nodes inside each mux channel in the overlay **source**; add `#undef` before every
re-`#define` of per-node macros (VC_ID, TEGRA_SINTERFACE…) so cpp stays warning-free; rebuild with
`make dtbs`. Then prove only the order changed:
```
python3 scripts/dt_probe_order.py --base <base.dtb> --dtbo <old.dtbo> --compare <new.dtbo>
```
(the remote-endpoint links must be identical by node path; raw phandle numbers always change.)

## 4. Capture timeout although the sensor reported stream-on OK
`[PIPELINE n] VI capture setup complete (channel_id=…, csi_stream=S, vc=V)` gives the CSI brick/VC that VI
waits on. Compare with the DT of the probed sensor (`tegra_sinterface`, `vc_id`, `num_lanes`,
`port-index`, `bus-width`) and with the deserializer port the camera is cabled to. The RCE trace
(`[RCE] CSI port EF …`, `MIPI clock rate`) is printed at each stream start. With no PHY/CRC errors and only
a timeout, no data reached that port: wrong port/VC/lane count, or the sensor isn't streaming
(go back to §3).

## 5. S_PARM / G_PARM returns `Invalid argument` (`VIDIOC_S_PARM: failed`) for every rate
Quick test: `v4l2-ctl -d /dev/videoN --set-parm=30` fails as well, and the sensor driver logs nothing.
That means the request never reached the driver. On kernel ≥ 6.8 (frame-interval ops in `pad_ops`) check
`drivers/media/v4l2-core/v4l2-common.c` of the **target kernel source**: if `v4l2_s_parm_cap()` /
`v4l2_g_parm_cap()` build `struct v4l2_subdev_frame_interval` without `.which = V4L2_SUBDEV_FORMAT_ACTIVE`,
`check_state()` in `v4l2-subdev.c` rejects it (which = 0 = TRY, no TRY state). Seen on 6.8.12-1029-tegra (L4T 39.2.2).
Fix (OOT, e-con builds only): in `nvidia-oot/.../vi/channel.c` `tegra_channel_s_parm/g_parm` call
`v4l2_subdev_call_state_active(sd, pad, set/get_frame_interval, &ival)` with `.which = ACTIVE`, under
`#if defined(CONFIG_VIDEO_ECAM) && defined(NV_V4L2_SUBDEV_PAD_OPS_STRUCT_HAS_GET_SET_FRAME_INTERVAL)`.
Reference implementation: `ecam_channel_parm()` in the STURDeCAM31 L4T39.2.2 OOT patch.

## 6. S_PARM succeeds but the rate stays at the default (e.g. 60 requested, 30 returned)
- Many e-con drivers match **`interval.denominator` exactly** against the mode's framerate list.
  `v4l2-ctl --set-parm=60` sends **1000/60000**, so nothing matches and the current rate is returned
  silently. Test with an exact 1/N: `python3 scripts/hw_sparm.py /dev/videoN 1 60`, then stream
  **without** `--set-parm`. GStreamer `framerate=60/1` and e-con apps send 1/N. This isn't a porting bug
  (the driver behaves the same on the source release); document it in the report.
- If 1/N also falls back, look for the driver's own guard (e.g. `check_60fps_enabled` → `UNABLE TO SET
  Camera to 60fps` when another camera on the same deserializer pair is streaming).

## 7. Image check
Measured fps is not proof of a valid image. Copy one frame and look at it:
```
v4l2-ctl -d /dev/videoN --stream-mmap --stream-count=1 --stream-skip=30 --stream-to=/tmp/f.uyvy
```
On the host convert UYVY → PNG (PIL: Y = bytes[1::2], U = bytes[0::4], V = bytes[2::4], merge YCbCr) and view it.
Check: not all-green/all-black, colours plausible, no tearing or shifted lines (a stride/width problem).

## 8. Fast iteration without reflashing, then make it permanent
1. Rebuild in staging only (`make dtbs` / `make modules …` with the same arguments as the run's build log).
2. Copy to the kit, keeping the original once: `cp -n <file> <file>.orig-flashed` (DTBO in `/boot`, module under
   `/lib/modules/<krel>/updates/...`), then `depmod`. Check `lsinitramfs /boot/initrd | grep <module>`: refresh the
   initrd only if the module is in it. Then reboot and retest.
3. Once it works: regenerate the affected patch (`oot_patch.py regen` + `verify`, `patch --dry-run -F0` on the
   original BSP), rerun `verify_modules.py` / `modversions.py` (including the stock importers), `dt_tool.py check`,
   then `rootfs_install.py plan --replan … --replace-any dtbo:<name>` (only when the installed file's sha256
   is this run's own earlier artifact in `rootfs_install_manifest.json`) → `apply` → `verify`. Keep the
   superseded patches/reports under `patches/superseded/`. Record in the report the on-kit backups and
   that the kit now matches the BSP (no reflash needed).

## Symptom → section
| First visible symptom | Go to |
|---|---|
| mux `probe failed`, MCU -121, empty `i2cdetect` | §1 |
| sensors -EIO at probe, only some ports | §2 |
| `/dev/video*` present, stream-on -121, `uncorr_err … timed out` | §3 |
| timeout, no sensor errors | §4 |
| `VIDIOC_S_PARM: failed: Invalid argument` | §5 |
| `Frame rate set to 30` after asking for 60 | §6 |
| kit resets during `unbind`/`rmmod` | §0 (don't do it; reboot) |

## Adding a new case to this file
After a new kit problem is fixed and verified (SKILL.md, *Learning from new errors*):
1. Add a row to the symptom table above. Use the **first visible** symptom, worded as the log/tool prints it.
2. Add a numbered section with: **Symptoms** (exact messages), **Meaning** (what the errno/message says),
   **Check** (copy-paste commands, kit vs host marked), **Cause** (shown by evidence), **Fix** (where, under which
   guard), **Proof** (what showed it worked). Use placeholders, not product names.
3. Add a dated entry for the run in `known-cases.md` that points back here (`§N`).
