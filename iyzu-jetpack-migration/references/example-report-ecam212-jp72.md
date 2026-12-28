# e-CAM212_CUONX port: L4T 36.4.3 (JP 6.2) → L4T 39.2.0 (JP 7.2)

Run: `~/econ-porting-workspace/staging/ecam212-jp72-20261208` · 2026-12-08 · skill IYZU_JetPack_Migration (`iyzu-jetpack-migration`) (first end-to-end test)

## Status summary
| # | Stage | Status | Evidence |
|---|---|---|---|
| 1-2 | Base BSP init | **PASS** (1 warning) | `reports/bsp_init.md` |
| 3-4 | Package discovery / source release | **PASS** (label conflict recorded) | `reports/package_inventory.json`, `reports/oot_refs.json` |
| 5 | Staging | **PASS** | `run.json`, `evidence/protect-*.json`, `stage.py check` = untouched ×3 |
| 6 | Driver port | **PASS (build)**; api_scan: original 3 findings → ported 0 active | `patches/module/*driver_port_delta.patch`, `reports/api_scan_*_driver.json` |
| 7 | OOT migration | **PASS** | `reports/oot_analysis_original_patch.json`, `patches/oot/*`, `reports/oot_patch_verify.json` |
| 8 | DT migration | **PASS** | `reports/dt_analysis.json`, `patches/dtb/*`, `reports/dtb_patch_verify.json` |
| 9 | Module patch | **PASS** | `patches/module/*L4T39.2.0_module.patch` |
| 10 | Firmware | **PASS** (overlay) | `reports/firmware_discovery.json`, `reports/firmware_install.json` |
| 10b | Userspace (ISP libs/files, app) | **BLOCKED** (both libraries), ISP files HELD, app NOT BUILT | `reports/userspace_abi.md` |
| 11 | NVIDIA OOT build | **PASS** | `logs/build-modules-1/` (OOT part; 0 warnings outside sensor_driver) |
| 12 | Customer module build | **PASS** after 1 fix | `logs/build-modules-1` (FAIL: gpio_cansleep) → `logs/build-sensor-2/result.json` passed |
| 13 | DTBO build + placement | **PASS** | `logs/build-dtbs-1/result.json`, `reports/dt_check.json` |
| 14 | Rootfs integration | **BLOCKED: waiting for user to run printed privileged steps**; manifest built | `reports/deploy_manifest.json`, `reports/rootfs_integration_commands.json` |
| 15 | Module verification | **PASS** (re-run after relocation) | `reports/module_verify.json`, `reports/crc_new_modules.json` |
| 16 | Flash readiness / hand-off | **BLOCKED** (staged rootfs, deploy verify, initrd, board facts) | `reports/flash_plan.json` |
| 17-18 | Force Recovery gate / flash (jetson-flash-image) | **NOT STARTED** (by design) | `references/08-flash-integration.md` |
| 19 | Hardware validation | **UNTESTED** | `references/09-hw-validation.md` |

## 1. Base BSP initialization
```
BSP root: 7.2/   Linux_for_Tegra source: 7.2/Linux_for_Tegra/source
Target JetPack: 7.2 (L4T evidence)   Target L4T: 39.2.0 (nv_tegra_release R39 REVISION 2.0, GCID 45755727)
Target kernel: 6.8.12, release 6.8.12-1021-tegra (matches kernel/Image banner, rootfs/lib/modules, OOT vermagic)
Kernel source = output: source/kernel/kernel-noble (in-tree build; .config, Image, Module.symvers present)
NVIDIA OOT: source/nvidia-oot (stock, 175 .ko built, e-con changes NOT applied)
DT overlay reference: source/hardware/nvidia/t23x/nv-public/overlay
Toolchain: 7.2/x-tools/aarch64-none-linux-gnu (gcc 13.2.0, crosstool-NG 1.26.0 — same as stock Image)
Config: MODVERSIONS=y, MODULE_SIG=y, MODULE_SIG_FORCE=n, LOCALVERSION=""
Staging: ~/econ-porting-workspace/staging/ecam212-jp72-20261208/Linux_for_Tegra   Status: PASS
```
Warning: `kernel/Image` is NVIDIA's stock Image, not the local build. Resolved by CRC analysis
(§8): local kernel tree and stock Image are CRC-identical for all core kernel symbols.

## 2. Source package
- Archive sha256 recorded (`evidence/original-archive.sha256`, re-checked OK at end). Extracted to `package/`.
- Product e-CAM212_CUONX (IMX662, RAW Bayer RGGB, tegracam, MCU), platforms Orin NX + Orin Nano (p3767 on p3768).
- Source release evidence: name L4T36.4.3; inner archive `..._L4T36.4.3_JP6.2.0_...`; prebuilt
  `e-con_cam.ko`/`tegra-camera.ko`/`capture-ivc.ko` vermagic **5.15.148-tegra**; install script `/lib/modules/5.15.148-tegra`.
- `release_integrity.md5` covers only the inner tarball (OK); all other files are unverified by the vendor manifest.
- Install script reviewed statically, not executed (overwrites `/boot/Image`, apt-get, jetson-io).

## 3. OOT patch migration
- Customer patch: `Kernel/e-CAM212_CUONX_JETSON_ONX_ONANO_L4T36.4.3_oot.patch` (10 files, 28 hunks).
- Historical patch-only references (`oot_patchs/`): customer patch is **identical** (normalized) to
  `L4T36.4.4_JP6.2.1_oot.patch`. Label conflicts: `L4T36.4.3_JP6.1.0` (36.4.3 is JP6.2) and
  `L4T36.3.0_JP6.0` are byte-identical in content; `L4T36.5.0_JP6.2.2` label-only. Nothing renamed.
- No historical NVIDIA OOT source tree was used or claimed. Target = `7.2/.../source/nvidia-oot`.

| Hunk | File | Analysis | Decision | Evidence |
|---|---|---|---|---|
| 1 | Makefile (target lists) | REJECT | migrated: `sensor-driver` added to `.PHONY`, modules, modules_install, clean | target Makefile layout changed (display target lists) |
| 2 | Makefile (`CONFIG_VIDEO_ECAM=y`) | CLEAN | applied | — |
| 3 | Makefile (`sensor-driver` recipe) | REJECT | migrated: `$(NVIDIA_HEADERS)`→`$(KERNEL_OUTPUT)` (undefined in target), `$(PARALLEL)`, add `srctree.nvidia-oot`, `srctree.nvconftest`, `KBUILD_EXTRA_SYMBOLS=nvidia-oot/Module.symvers`; PWM_MCU branch kept | target Makefile variables; historical 39.2.0 patch uses the same approach |
| 4 | nvidia-oot/Makefile | FUZZ_REVIEW | migrated after target `-Werror`/`-Wmissing-prototypes` block | target `nvidia-oot/Makefile:36-37` |
| 5-9 | max96712.c | CLEAN | applied | — |
| 10 | max96712.c remove `return 0` | CLEAN (dry-run) | **dropped**: `remove` is `void` on 6.8 (`NV_I2C_DRIVER_STRUCT_REMOVE_RETURN_TYPE_INT` undefined in target conftest); would break `-Werror`; int case already returns 0 | `out/nvidia-conftest/nvidia/conftest/functions.h:88`, `max96712.c:271-283` |
| 11 | sensor_common.c bayer_wdr_dol formats | LIKELY_PRESENT | dropped | target `sensor_common.c:318-327` |
| 12 | tegracam_ctrls.c | CLEAN | applied | — |
| 13, 15 | channel.c | CLEAN | applied | — |
| 14 | channel.c timestamp | FUZZ_REVIEW | migrated into `else` branch after `vb->timecode.seconds` | target `tegra_channel_ring_buffer` |
| 16-20 | vi5_fops.c | CLEAN | applied | — |
| 21 | vi5_fops.c stream monitor at `uncorr_err:` | FUZZ_REVIEW (fuzz placed it 69 lines away) | migrated directly after `uncorr_err:` label, before new `-ETIMEDOUT` handling | target `vi5_capture_dequeue` |
| 22 | vi5_fops.c econ EXPORT_SYMBOLs | FUZZ_REVIEW | migrated after `vi5_capture_dequeue()` | — |
| 23 | vi5_formats.h | CLEAN | applied | — |
| 24, 28 | capture-ivc(-priv) | ALREADY_PRESENT | dropped | target `capture-ivc-priv.h:30`, `capture-ivc.c:811-812` |
| 25, 27 | capture-ivc.c include/define, up() | LIKELY_PRESENT | dropped | `capture-ivc.c:19,27,522` |
| 26 | capture-ivc.c down_timeout | DUP_HAZARD (plain `patch` "succeeds") | dropped | `capture-ivc.c:354-355` |
Not adopted from historical 39.2.0 patch: `sensor_common.c` nested i2c-mux change (not in customer patch; e-CAM212 uses `i2c-mux-gpio`, handled by target code).

Generated: `patches/oot/e-CAM212_CUONX_JETSON_ONX_ONANO_L4T39.2.0_oot.patch` (7 files, sha256 9743e0d6…).
Fresh re-apply: fuzz 0 on baseline copy, byte-identical to staging (PASS); also `--dry-run -F0` on full original tree: clean.

## 4. Driver changes (`patches/module/*driver_port_delta.patch`)
| Change | Reason / target evidence |
|---|---|
| `#include <nvidia/conftest.h>` | conftest guards used below |
| probe: 1-arg under `NV_I2C_DRIVER_STRUCT_PROBE_WITHOUT_I2C_DEVICE_ID_ARG`, `id = i2c_client_get_device_id(client)` | `include/linux/i2c.h:192,275`; conftest defines macro; pattern `nv_imx219.c:695-700` |
| remove: `void` under `NV_I2C_DRIVER_STRUCT_REMOVE_RETURN_TYPE_INT`, guarded `return 0` | `i2c.h:276`; `nv_imx219.c:759-783` |
| `gpio_cansleep(gpio)` → `gpiod_cansleep(gpio_to_desc(gpio))` | build error on 6.8; `linux/gpio/consumer.h:165,171`; target `ar1335_common.c:778` |
Classification: tegracam (`tegracam_device_register`/`v4l2subdev_register`), pixels from DT (bayer rggb, 10-bit). Sensor tables, MCU protocol and firmware path untouched. No source-release (JP6.2) tree was available, so the reference `diff` step was not possible; evidence is target-only, as recorded.
Remaining compiler warnings (customer code, unchanged behaviour): 11 `-Wmissing-prototypes`, 6 `-Wenum-conversion`, 3 `-Waddress`, 2 `-Wunused-function`, **2 `-Wframe-larger-than` (2064/2080-byte stack frames in firmware-update paths)** — recommend e-con review.

## 5. Module patch
Driver staged at `source/sensor_driver/e-CAM212_CUONX/`; Makefile adds `LINUXINCLUDE += -I$(srctree.nvconftest) -I$(srctree.nvidia-oot)/include`.
Deliverable: `patches/module/e-CAM212_CUONX_JETSON_ONX_ONANO_L4T39.2.0_module.patch` (new-file patch, 4 files, verify PASS).

## 6. Device tree
- 5 new files kept byte-for-byte; only `overlay/Makefile` `dtbo-y` lines re-anchored (REJECT at old context).
- Includes, macros (`JETSON_COMPATIBLE_P3768`, `GPIO_ACTIVE_HIGH` from target; `CAM0_PWDN`, `CAM1_PWDN`, `CAM_I2C_MUX` local), external labels `cam_i2c`, `gpio_aon` all resolve in target.
- NVIDIA R39.2.0 imx219 overlays hog GPIOs under `gpio@6000d000` (not in the p3767/p3768 base DTB); customer's `gpio@2200000` hog retained (valid main GPIO controller).
- Build: BSP `make dtbs` (fresh DTBOs). 9 warnings on new overlays (`label_is_string`, `graph_child_address`) — same classes NVIDIA's own overlays emit.
- fdtoverlay onto `tegra234-p3768-0000+p3767-0000-nv.dtb` and `…-0005-nv-super.dtb`: rc 0 for 2-lane and 4-lane; fixups resolved; `imx662_a@42`/`imx662_c@42` (4-lane: CAM1 only by design) and `mcu_fw_name` present.
- Generated: `patches/dtb/e-CAM212_CUONX_JETSON_ONX_ONANO_L4T39.2.0_dtb.patch` (verify PASS).

## 7. Firmware
`request_firmware(&mcu_fw, mcu_fw_name, …)` (`cam_common.c:1714`) ← DT `mcu_fw_name = "imx662_cam_fw.bin"` ← `Firmware/imx662_cam_fw.bin` (sha256 ab172e7d…, Intel-HEX text). Not present in target rootfs. Installed to `rootfs-overlay/lib/firmware/imx662_cam_fw.bin` (checksum PASS).

## 8. Build and verification
- Commands: `make modules kernel_name=noble system_type=l4t NVIDIA_DISPLAY_MODULE_TARGETS= SENSOR_DRIVER=e-CAM212_CUONX KERNEL_HEADERS=KERNEL_OUTPUT=<kernel-noble> CROSS_COMPILE=<x-tools>` (display drivers deliberately skipped); sensor rebuild with the identical kbuild command the Makefile's `sensor-driver` recipe emits (`make -n`).
- Modules (all aarch64, vermagic 6.8.12-1021-tegra, fresh, 0 unresolved symbols):
  `tegra-camera.ko` ce7e4d9c… (exports econ_dev_name, econ_err_hand_q, econ_frame_err_track, econ_stream_monitor, vi5_err_cam_num), `max96712.ko` 9886644c… (exports total_connected_cam), `e-con_cam.ko` 1d4faa6a… (depends tegra-camera, videodev), `capture-ivc.ko` (rebuilt, not needed: no remaining e-con delta).
- CRC checks: new modules vs kernel + new OOT symvers: 399/399 imports match. Stock camera modules that stay installed (33 in `updates/drivers/media`, rtcpu) vs new OOT exports: 238/238 match. Stock modules vs local kernel: 8545 checks, only `host1x_*` name collisions (OOT provider), no core-kernel mismatch ⇒ modules built here are compatible with the stock `kernel/Image`.
- Protected original trees (`kernel-noble`, `nvidia-oot`, `hardware`): untouched after all builds.

## 9. Generated artifacts (staging)
`rootfs-overlay/` (sha256 list `reports/rootfs_overlay.sha256`): `lib/modules/6.8.12-1021-tegra/updates/{drivers/media/platform/tegra/camera/tegra-camera.ko, drivers/media/i2c/max96712.ko, e-con_cam.ko}`, `lib/firmware/imx662_cam_fw.bin`, `boot/tegra234-p3767-camera-p3768-eimx662-{2,4}lane.dtbo`; DTBOs also in `Linux_for_Tegra/kernel/dtb/`. Patches in `patches/{oot,dtb,module}/`.

## 10. Package components not integrated
| Component | Reason |
|---|---|
| `misc/libnvisppg.so` | JP6.2 build; imports `IspProgram::getProgramPtr`, not exported by any R39.2.0 NVIDIA lib → would break ISP. **Blocker: need e-con JP7.2 build.** |
| `misc/libnvcamerautils.so` | **BLOCKED**: JP6.2 build would replace NVIDIA's R39.2.0 copy and lacks `nvcamerautils::logWarning(...)`, imported by R39.2.0 `libnvargus.so`/`_socketclient`/`_socketserver` → would break Argus. Need e-con JP7.2 build. |
| `misc/camera_overrides_jetson-{onx,onano}.isp` (identical) | ISP tuning data; target ISP compatibility untested; integrate to `/var/nvidia/nvcam/settings/camera_overrides.isp` only with user approval / after hardware test. |
| `misc/max-isp-vi-clks.sh` | Runtime clock script (target-side); copy on request; review on target. |
| `Application/eCAM_argus_camera` | Source must be rebuilt for JP7.2 (prebuilt binary is JP6.2). Not built here. |
| Prebuilt `.ko`/`.dtbo` (5.15) | Wrong kernel; evidence only. |

## 11. Remaining blockers / decisions
1. Staged rootfs creation + overlay merge + depmod need sudo — commands in `reports/rootfs_integration_commands.json` (user runs after review).
2. Overlay activation: jetson-io on target (package method) vs extlinux `OVERLAYS` at flash time — user decision.
3. Lane configuration (2-lane vs 4-lane) and platform SKU / storage / board conf for flashing.
4. Modules are unsigned; works with MODULE_SIG (non-forced) + taint; incompatible with enforced signature / Secure Boot lockdown.
5. e-con JP7.2 builds of `libnvisppg.so` / `libnvcamerautils.so`; ISP override validation.

## 12. Hardware validation
UNTESTED. No kit was flashed (test restriction). Required checks: `references/09-hw-validation.md`.

## 13. Assumptions and limitations
- No JP6.2 NVIDIA source tree available: source-side comparison relied on the customer patch context and historical patches only.
- `capture-ivc.ko` rebuilt but intentionally not installed (no e-con delta remains on R39.2.0).
- Full `make modules` was not re-run after the sensor fix to avoid a redundant full OOT rebuild; the sensor module was rebuilt with the Makefile's own recipe command.

## 14. Continuation 2026-12-08 (universal-skill pass)
- Workspace relocated out of the skill: run now `~/econ-porting-workspace/staging/ecam212-jp72-20261208`
  (`relocation.json` maps the old paths; evidence files not rewritten). Protected trees re-checked: untouched.
- Reused artifacts re-verified before reuse: overlay `.ko`/`.dtbo` byte-identical to build outputs, no
  source newer than the build, firmware sha256 == package, `verify_modules` PASS, CRCs 345/345 match.
- `api_scan.py` on the original driver reproduces exactly the three API changes fixed by hand
  (`gpio_cansleep`, probe arity, remove return); on the ported driver: no active findings. Three
  identifiers (`calibration_init/exit`, `pca9685_init`) are only used under `FRAME_SYNC_MODE_ENABLED` /
  `TRIGGER_FREQUENCY_ENABLED`, which the package never defines (inactive features, reported).
- `userspace_abi.py`: `libnvisppg.so` BLOCKED (missing `IspProgram::getProgramPtr(void*&)`);
  `libnvcamerautils.so` BLOCKED (replacement check, see §10). Vendor request: `reports/userspace_abi.md`.
- Deployment manifest (`reports/deploy_manifest.json`): new = 2 DTBOs (rootfs/boot + kernel/dtb), firmware,
  `e-con_cam.ko`; replaces-stock = `tegra-camera.ko`, `max96712.ko` (both carry e-con OOT changes; stock
  sha256 recorded for rollback). The in-kernel staging `max96712.ko` was already shadowed by `updates/` in stock.
  Excluded with reasons: both libraries, ISP files (HELD), app (NOT BUILT), clock script (manual).
- Privileged steps regenerated (`reports/rootfs_integration_commands.json`): copy rootfs, 6× `install -D`,
  `depmod`, `tools/l4t_update_initrd.sh` (staged tree). **The previously printed overlay
  `rsync -rlt ... rootfs-overlay/ rootfs/` was unsafe** — target rootfs is merged-/usr (`lib -> usr/lib`)
  and that rsync would have replaced the symlink with a directory. It was never run; replaced by per-file install.
- Flash hand-off: `flash_plan.py` BLOCKED pending the privileged steps, deploy verify, initrd refresh and
  board facts (module, carrier, boot device, conf, overlay activation). A host `lsusb` probe showed a
  device `0955:7523 NVIDIA Corp. APX` (T234 family in recovery mode) attached; it was not touched.
- Same package analysed against a second target (JP6.0 sources, 5.15.136, analysis-only): OOT 25 CLEAN /
  2 FUZZ / 1 REJECT; ported driver has no active API findings there (conftest-guarded).
- Dependencies (`reports/deps.json`, 2026-12-08): core, build and deploy tools all present; driver helper
  skill present. Flashing skill `jetson-flash-image` found at `~/.claude/skills/jetson-flash-image`,
  documents T234 + NVMe and has RCM + confirmation gates → AVAILABLE-WITH-WARNINGS: the user-level copy
  lacks the bundle's `context/` and sibling `jetson-promote-image`/`jetson-derive-carrier` files it links
  to (present in the local NVIDIA clone, origin github.com/NVIDIA-AI-IOT/jetson-bsp-skills). Rediscover
  before stage 16.
