# Stage 6: Camera driver migration (any kernel → any kernel)

Port the customer's driver, mode handling, Makefile and device tree using the target BSP as the only
authority. Helpers: `scripts/porting.py` (`intake`, `classify`, `diff`, `build`) and `scripts/api_scan.py`.
Reference groups for choosing which NVIDIA driver to compare against: `references/driver-reference-map.yaml`.
Derive every change from actual source and target files. Never substitute another sensor's register tables
or firmware. Helpers collect evidence; they never rewrite APIs automatically.

## 0. Intake
```bash
python3 scripts/porting.py intake --customer <staged driver dir> --target-jetpack <label> --target-lft <target Linux_for_Tegra> \
  [--source-jetpack <label> --source-lft <source Linux_for_Tegra>] > <run>/evidence/driver_intake.json
```
Records L4T/kernel identity of both trees and a checksum inventory of the customer source. Directory names
and package suffixes do not establish release identity; JetPack labels are the user's and are never mapped
to L4T by guesswork. `--source-lft`/`--source-jetpack` are optional: without a source `Linux_for_Tegra`, run
`intake` with the target only (it still records the customer checksums), skip `diff` and rely on `api_scan.py`
against the target (the target is the authority either way). OOT patches are migrated in stage 7
(`03-oot-migration.md`); when a module build needs e-con OOT changes, port the driver against the staged,
patched OOT.

## Where the driver comes from
- `*_module.patch` creating `<product>/` → stage it (`05-module-patch.md`) into
  `<staging>/source/sensor_driver/<product>`, snapshot to `<run>/baseline/module/`.
- A driver source dir in the package or from the user (Mode A) → copy into staging, snapshot.
Port only the staged copy.

## 1. Classify
`porting.py classify <driver>` and `api_scan.py` both report the framework:
`tegracam` (Argus/ISP RAW path: `tegracam_device_register` + `tegracam_v4l2subdev_register`),
`direct-v4l2` (YUV/MCU or generic V4L2: `v4l2_i2c_subdev_init`, `v4l2_async_register_subdev*`),
`mixed-review`. Pixel format for tegracam drivers usually comes from DT (`mode_type`, `pixel_phase`).
- `classify` strips comments and string literals, skips generated `*.mod.c` and returns line evidence. It does
  not evaluate preprocessor branches, prove call reachability or resolve MCU-reported formats: inspect active
  source paths, the Makefile's translation units and embedded firmware includes yourself.
- Framework and pixels are separate decisions. Direct V4L2 registration + YUV/MCU evidence → group
  `direct-yuv-mcu` (`ar1335_common.c`). Tegracam + confirmed RAW/NVIDIA ISP context → NVIDIA sensor
  references (`raw-tegracam`, …). `lt6911uxc` is a tegracam *bridge* (tegracam does not prove RAW). Many e-con
  tegracam drivers still speak an MCU protocol. Comments, `.mod.c` and sensor-name similarity are not evidence.
- Ask for unresolved pixel/role details while continuing independent analysis. Keep support components
  (SerDes, GPIO mux) separate from the camera group.

## 1b. Diff only the selected target reference (when a source `Linux_for_Tegra` exists)
```bash
python3 scripts/porting.py diff --source-lft <src LfT> --target-lft <tgt LfT> --driver <reference>.c \
  [--mode-table <reference>_mode_tbls.h] [--serdes max9296.c ...] --out <run>/evidence/refdiff-<new>
```
The only porting reference is `<Linux_for_Tegra>/source/nvidia-oot/drivers/media/i2c` of each release. Pass the
single classifier-selected basename with `--driver`; add its own mode table and only the SerDes files the
customer really uses. Never bulk-diff the folder or diff `*.mod.c`; the helper refuses globs, paths, existing
output dirs and output inside the reference trees. For each applicable change record the source-reference
evidence, the target-reference evidence and the customer site. Compare the customer driver with the target even
when the reference pair is identical: guards may already exist in both (e.g. `nv_imx219.c` already uses NVIDIA
feature guards for probe arity and remove type). Separate API changes from sensor behaviour, registers,
firmware and local customizations; inspect local provenance before blaming a difference on JetPack. One
comparison never proves every release pair is supported.

## 2. API scan against the TARGET headers
```bash
python3 scripts/api_scan.py --driver <staging driver> --target-kernel <target kernel src> \
  --target-oot <target nvidia-oot> --target-config <target kernel out>/.config \
  [--source-kernel <source kernel src> --source-oot <source nvidia-oot>] --json <run>/reports/api_scan.json
```
No version-specific rule list: every finding is a difference between the driver and the actual
target headers.
| Finding | Meaning | Typical resolution (verify in the target!) |
|---|---|---|
| `missing_identifiers` (active) | function/macro used but declared in no target header | find the target replacement in target reference drivers (`nvidia-oot/drivers/media/i2c/*.c`) and headers |
| `missing_identifiers` inactive-feature | only used under `#ifdef X` never defined by driver/Makefile | report; port when the feature is enabled |
| `missing_identifiers` build-guarded | only under `NV_*`/`CONFIG_*` guards | the target conftest/Kconfig decides; check the guard exists in target `scripts/conftest` |
| `struct_members` | `.member =` not in the target struct | e.g. ops moved between structs; follow target reference drivers |
| `i2c_callbacks` | probe arity / remove return type differ from target `struct i2c_driver` | use the target's conftest guards (`NV_I2C_DRIVER_STRUCT_*`) like target reference drivers do, so one source builds on both |
| `i2c_callbacks` "probe body uses its i2c_device_id argument" | the 2-arg probe dereferences `id` (e.g. `id->driver_data`) | under `NV_I2C_DRIVER_STRUCT_PROBE_WITHOUT_I2C_DEVICE_ID_ARG` declare `const struct i2c_device_id *id = i2c_client_get_device_id(client);` as the first statement (same id-table match the old argument used) |
| `kconfig` | CONFIG_* the driver needs vs target `.config` | `absent` = vendor flag (e.g. passed by Makefile), `n` = dependency missing |
With source headers given, identifiers absent from both releases are filtered as driver-local.
A target without kernel headers returns `INCOMPLETE-TARGET-HEADERS` (no findings are claimed).

## 3. Port with target evidence
For each finding: customer site (file:line) → target evidence (header file:line, reference driver
file:line, conftest macro) → change → reason. Prefer the target's own conftest guards over
`LINUX_VERSION_CODE` when the target reference drivers use them (keeps the driver buildable on
older and newer releases). Add NVIDIA include/conftest paths to the driver Makefile the way the
target build expects (e.g. `LINUXINCLUDE += -I$(srctree.nvconftest) -I$(srctree.nvidia-oot)/include`
when the target top-level Makefile passes those variables).

Areas to review even without findings: I2C transfer helpers, GPIO (legacy integer GPIO vs gpiod),
regulators/clocks (`devm_*` variants), V4L2 subdev core/video/pad ops, media entity ops and pads,
frame-interval and format ops, PM ops, firmware loading, `camera_common`/`tegracam` structs and
callbacks, MCU/ISP protocol code, exported symbols the driver imports from e-con OOT changes.
After porting, `api_scan.py` still lists findings that sit in the *inactive* branch of a conftest guard (e.g. the
int-returning `remove` wrapper under `NV_I2C_DRIVER_STRUCT_REMOVE_RETURN_TYPE_INT`, `.g_frame_interval` under
`!NV_V4L2_SUBDEV_PAD_OPS_STRUCT_HAS_GET_SET_FRAME_INTERVAL`) or inside `#if 0`: confirm against the target
`out/nvidia-conftest/nvidia/conftest.h` and the build, and report them as build-guarded.
Direct-V4L2 (MCU/YUV) drivers on kernel 6.8: `v4l2_s_parm_cap()/g_parm_cap()` leave `which` = TRY and these drivers
have no subdev active state, so S_PARM/G_PARM return -EINVAL unless the OOT `channel.c` calls the pad ops with
`which = ACTIVE` (`ecam_channel_parm()`, see `10-hw-debugging.md` §5). Check `drivers/media/v4l2-core/v4l2-common.c`
of the target kernel; observed on 6.8.12-1021 and -1029.

## 4. Preserve
Register/mode tables, MCU protocol, firmware names (`mcu_fw_name`), frame-sync and stream-monitor
hooks, MCU-discovered formats, DT property names/types and DT contracts. Edit only staged customer and
integration files. Inspect callback declarations and every return path, headers, structs, build include paths
and object guards. Never take fixes from another kernel's driver without target evidence. Missing DT examples
need customer input; do not search other folders for porting references.

## 5. Verify
Rerun `api_scan.py` on the ported driver (expect no active findings), build (stage 11-12) with the
freshness-checked runner (`porting.py build`, `07-build-install.md`), compare with the original driver
behaviour on hardware (stage 19).
- `porting.py build` needs a staging root containing `.porting-staging`, defaults to plan-only, runs an argument
  vector without a shell and is **not a sandbox**: review the command, environment, symlinks and absolute paths
  before `--execute`. Nonzero exit, a missing artifact, or an artifact with unchanged mtime+hash ⇒
  `failed-or-unverified`. An incremental no-op can be legitimate but cannot prove freshness: clean/rebuild in
  staging or prove provenance (mtime vs newest changed source, e-con symbols in the `.ko`).
- Read the actual Makefiles to choose commands (ARCH/CROSS_COMPILE, KERNEL_HEADERS/KERNEL_OUTPUT,
  `Module.symvers`, generated NVIDIA conftest includes). No universal make recipe exists; when `modules` is
  customized, select explicit OOT targets. The stock R39.2.0 `source/Makefile` has no sensor-driver target; one
  exists only after the customer OOT patch is migrated (and then `modules` may build only the sensor driver).
  Without it, build the driver as an external module (`05-module-patch.md` step 3).
- One fresh `.ko` does not prove every required OOT module was built: read the full log and object membership.
  Check architecture (`readelf`), vermagic/dependencies (`modinfo`), unresolved symbols and DT compiler output.
- Compilation is not streaming. Hardware: probe/firmware, controls, modes, VI/CSI errors, repeated streaming,
  Argus for RAW and V4L2 capture for YUV.

## Driver port report (in the run report)
Input versions and identity evidence, hashes, board/DT/firmware, classification and its uncertainty, chosen
reference paths, per-change evidence and applicability, final source patch, build commands/logs/artifact
hashes and status, missing inputs and blockers. Keep verified observations, user statements and inferences
apart; list required hardware tests.

## Mode A finish
Report changes, evidence and build results; list remaining package stages (OOT, DT, firmware,
userspace, rootfs, flashing, hardware validation) and ask whether to continue.
