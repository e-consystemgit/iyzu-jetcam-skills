# Stages 5, 11-15: Staging, builds, verification, staged rootfs, deployment manifest

## Staging (stage 5)
```bash
W=${ECON_PORTING_WORKSPACE:-~/econ-porting-workspace}; RUN=$W/staging/<run-id>
python3 scripts/stage.py create --bsp <BASE_BSP>/Linux_for_Tegra --run $RUN            # plan only
python3 scripts/stage.py create --bsp <BASE_BSP>/Linux_for_Tegra --run $RUN --execute
python3 scripts/stage.py protect --run $RUN --tree <BASE_BSP>/Linux_for_Tegra/source/kernel/<kernel dir from bsp_init>
python3 scripts/stage.py protect --run $RUN --tree <BASE_BSP>/Linux_for_Tegra/source/nvidia-oot
python3 scripts/stage.py protect --run $RUN --tree <BASE_BSP>/Linux_for_Tegra/source/hardware
```
Copies `Linux_for_Tegra` except `rootfs/` (root-owned → staged later by printed privileged steps),
every kernel source dir found under `source/kernel/` (shared **read-only** as
`KERNEL_HEADERS`/`KERNEL_OUTPUT`; external-module builds write only in `M=`; `--copy-kernel` copies
it instead), `source/*.tbz2` and the flash images `bootloader/system.img{,.raw}` (~14 GB on R39; image
generation uses the target BSP, never staging). Check free disk first: a run needs ~3-7 GB. `stage.py check --run $RUN` must report every protected tree
`untouched` after each build. If a run or BSP is moved later: `stage.py relocate --run $RUN --map OLD=NEW`.
Layout: `package/ baseline/{oot,dtb,module} patches/{oot,dtb,module} logs/ reports/ evidence/ rootfs-overlay/ Linux_for_Tegra/`.

## Builds (stages 11-13): use the target BSP's own build entry
Read the target `source/Makefile` (and `nvbuild.sh` if present) first: targets, how goals are
forwarded, when conftest is generated, which variables exist. Build through it with the toolchain
`bsp_init.py` found, using the freshness-checked runner (`scripts/porting.py`):
```bash
python3 scripts/porting.py build --workspace $RUN --cwd Linux_for_Tegra/source --stage oot-after-port --execute \
  --artifact <each expected .ko relative to RUN> --log $RUN/logs/build-modules -- \
  make <target build goal> KERNEL_HEADERS=<kernel src> KERNEL_OUTPUT=<kernel out> CROSS_COMPILE=<prefix> [VAR=...]
```
Example observed on one release: `make modules kernel_name=noble system_type=l4t NVIDIA_DISPLAY_MODULE_TARGETS=
SENSOR_DRIVER=<product>` (display skipped: untouched by camera ports — say so in the report).
Changing a global ccflag (e.g. `CONFIG_VIDEO_ECAM`) rebuilds all OOT objects (fresh). Check the full
log (`grep -E 'error:|warning:'`); judge success by the runner's result.json, not a piped exit code.

## Verify (stage 15 inputs)
`modversions.py` with several `--symvers`: a symbol exported by more than one provider (e.g. `host1x_*` by the
in-tree kernel host1x and by NVIDIA OOT host1x, different CRCs) is consistent if the import matches ANY provider;
it is listed under `multi_provider`, not as a mismatch. Strongest proof for a replaced stock module: its
`__versions` imports equal the stock copy's for every common symbol (only new imports differ).
A second `porting.py build` that recompiles nothing marks unchanged artifacts `fresh: false`: prove freshness by
mtime vs the newest changed source and by the e-con symbols in the .ko (`nm`). The conftest "Failed CC version
check" warning appears when the kernel banner carries `, GNU ld ...` after the same gcc version: compare versions.
```bash
python3 scripts/verify_modules.py <every new/changed .ko> --kernel-out <kernel out> \
  --symvers <staging>/source/nvidia-oot/Module.symvers --nm <prefix>nm --since-file $RUN/run.json \
  --json $RUN/reports/module_verify.json
python3 scripts/modversions.py --symvers <kernel out>/Module.symvers --symvers <staging>/source/nvidia-oot/Module.symvers \
  --ko <new .ko ...> --json $RUN/reports/crc_new_modules.json          # cross objcopy auto-discovered
python3 scripts/modversions.py --symvers <staging>/source/nvidia-oot/Module.symvers \
  --ko <stock rootfs modules that import the rebuilt ones> --json $RUN/reports/crc_stock_vs_new_oot.json
python3 scripts/stage.py check --run $RUN
```
PASS needs: aarch64, vermagic == target `kernel.release`, no unresolved symbols, fresh, CRCs match the
kernel that will be flashed, symbols the driver imports from e-con OOT changes are exported.
Unsigned modules: state the signature policy (`MODULE_SIG`, `_FORCE`, lockdown) of the flashed kernel.

## Stage 14: automatic integration into the target BSP rootfs
The destination is the rootfs of the target BSP found from the working directory
(`bsp_locate.py`: `<cwd>/Linux_for_Tegra/rootfs`, canonical path; never an earlier run's staged copy).
Installation is done by Claude with `scripts/rootfs_install.py`; never hand the user a list of copy commands.

### 1. Plan (read-only, no privilege)
Pass the **build outputs themselves** (not copies) and the package firmware:
```bash
python3 scripts/rootfs_install.py plan --run $RUN [--bsp <L4T if not found from cwd>] \
  --module <built .ko> ... [--module-dest NAME=<dir under lib/modules/<krel>>] \
  --replace <stock module>=<evidence: which port change touches its source> ... \
  --preserve <stock module the port must not touch> ... \
  --firmware <package firmware file> ... --dtbo <built .dtbo> ... \
  --userspace <lib/ISP file/app/script>=<dest under rootfs>[:<mode>] ...   # compatible userspace components
# exclusions come from <run>/components.json (components.py); --excluded "<item>=<reason>" is legacy free text
```
Everything comes from the target: kernel release (rootfs `lib/modules/*` ∩ `kernel/Image` banner),
depmod search order (`etc/depmod.d`), the OOT module dir (first search dir holding stock modules,
e.g. `updates/`), firmware dir, DTBO dirs (`rootfs/boot` for jetson-io/extlinux + `Linux_for_Tegra/kernel/dtb`
for flash-conf), initrd procedure (the BSP's own `tools/l4t_update_initrd.sh`; absent ⇒ BLOCKED, discover
the release's procedure, never borrow another release's tool). Per artifact:
- module: arch, vermagic == target release, every `depends=` resolvable in the target or the plan, a PASS
  `verify_modules.py` entry and (MODVERSIONS) a PASS `modversions.py` entry for **this sha256**.
  Destination = the stock copy modprobe resolves today (⇒ `replace`, requires `--replace` evidence) or
  `<OOT dir>/<name>` (⇒ `new`; a higher-priority copy that would shadow it is a blocker). Lower-priority
  copies (e.g. an in-kernel staging driver under `kernel/`) are recorded as shadowed.
  Replacement decisions are per package and target: a stock module is replaced only when the port changed
  its source; modules whose changes are already in the target stay stock (`--preserve`).
- firmware: name must be in `fw_tool.py` discovery (driver `request_firmware()` / DT property), sha must
  equal the package file; destination `<fw dir>/<same name>`; missing source ⇒ BLOCKED (never a placeholder).
- DTBO: built output; existing different file of the same name ⇒ BLOCKED without `--replace-any dtbo:<name>`.
- userspace: ELF ⇒ COMPATIBLE `userspace_abi.py` result for this sha256; existing different file ⇒
  `--replace-any file:<name>` (backed up); mapped to its register id (`library:<name>`, `isp-tuning:<name>`, …).
- a component EXCLUDED in `<run>/components.json` cannot be planned (problem); it is listed as excluded.
- ISP tuning: every required `isp-tuning:<name>` of the register (package `misc/*.isp`) is added automatically
  as `var/nvidia/nvcam/settings/<name>` (`--no-isp` to skip); none registered ⇒ nothing added. The user's
  `components.py isp-select` choice is also added as `var/nvidia/nvcam/settings/camera_overrides.isp`.
- A BLOCKED `--extend` is written to `rootfs_install_plan.extend-blocked.json`; the applied plan stays unchanged.
- DTBO activation via extlinux (user's choice of overlay + lanes): `plan [--extend] --extlinux-overlay <dtbo>
  --extlinux-fdt <board DTB_FILE>` generates `<run>/build/extlinux/extlinux.conf` from the target's file
  (adds/extends `OVERLAYS /boot/<dtbo>` in the DEFAULT label only, and `FDT /boot/dtb/kernel_<DTB_FILE>` when the
  label has no FDT). **OVERLAYS needs FDT**: on R39.2.0 (Orin Nano devkit) a label with OVERLAYS but no FDT
  booted without the overlay; Jetson-IO always writes both. The plan blocks OVERLAYS without FDT. The
  `/boot/dtb/kernel_<DTB_FILE>` copy is written by the flash tool (absent from a host rootfs before flashing);
  `DTB_FILE` is the one the flash resolved from EEPROM (e.g. `...+p3767-0005-nv.dtb`). It installs it as entry `activation:extlinux.conf` (backup, sha256 verify,
  rollback restores the original). The DTBO must be planned/installed under `/boot`; changing overlays after
  install ⇒ roll back first. Jetson-IO activation after first boot remains the alternative
  (`sudo /opt/nvidia/jetson-io/config-by-hardware.py -n <header#>="<overlay-name>"`, reboot) and is what most
  e-con install scripts do; it requires the overlay's `jetson-header-name` to be one the target Jetson-IO knows
  (see 04-dt-porting.md).
- Adding components after an applied install: `plan --extend` appends only the new entries and keeps the
  existing ones (stock checksums, backups) verbatim; a plain re-plan is refused. `apply` then installs only the
  new files; depmod/initrd rerun only if modules changed.
Also snapshots the sha256 of every stock module (preservation check) and the initrd outputs.
`status` READY or BLOCKED with problems; fix and re-plan.

### 2. Authorization, then apply
Show the user: target `Linux_for_Tegra` and rootfs path, kernel release, each destination with action
(new / replace + evidence), preserved modules, depmod, initrd refresh, backups location. Modifying the
target BSP rootfs needs the user's explicit OK **for this run and this rootfs** (once given, do not ask again
for resumes of the same plan). Then:
```bash
python3 scripts/rootfs_install.py apply --run $RUN --authorized
```
One privileged worker does everything (exit status checked at each step, journal in
`reports/rootfs_install_state.json`): backup of each replaced stock file to `$RUN/backup/` → temp copy in the
destination dir → `root:root` `0644` → atomic rename (follows `lib -> usr/lib`; symlinks resolved inside the
rootfs, never on the host) → sha256 == build artifact → `depmod -b <rootfs> -C <rootfs>/etc/depmod.d [-e -F System.map] <krel>`
→ backup initrd outputs → BSP initrd tool → outputs rewritten. No recursive chmod/chown, no directory rsync.

Privilege: `sudo -n` if credentials are cached; else `sudo -A` with a desktop password dialog
(`$SUDO_ASKPASS` or `scripts/askpass.sh`: zenity/kdialog/ssh-askpass); else `sudo` on a real terminal. The
password goes from the user to sudo only — never ask for it in chat, never store it. If none of these exist
the result is `NEEDS-USER-SUDO` with exactly one command for the user (`! sudo ... _worker ...`), then run
`verify`. `SUDO-FAILED` (cancelled/wrong password) leaves the rootfs untouched: report it, offer a retry.

### 3. Verify (automatic after apply; also standalone)
```bash
python3 scripts/rootfs_install.py verify --run $RUN      # -> reports/rootfs_install_{verify.json,verify.md,manifest.json}
python3 scripts/rootfs_install.py status --run $RUN      # plan vs actual per file + journal
```
Checks: every file at its destination with the build/package sha256, owner, mode; replaced files backed up;
firmware requested + package sha; `modules.dep` (+ `.alias`, `.symbols`, `.bin`) regenerated after install;
each module listed, resolved to the installed copy by search priority, dependencies resolvable, duplicates
only in lower-priority dirs; host `modprobe -d <rootfs> -S <krel> --show-depends`; every unrelated stock module
and every `--preserve` module unchanged vs the snapshot; initrd outputs rewritten after the module install.
The manifest lists source, source sha256, destination, installed sha256, owner/mode, install status and
replacement status (stock sha256 + backup + evidence) per file, plus a `components` section from the run's
register: `required_included`, `explicitly_excluded` (reason, decider), `missing_required`,
`pending_compatibility`, `pending_install`, `not_deployed_installers`, `blocking`. The file-level verify
status covers what was installed; the component section says whether the package is complete.

### 4. Failure, resume, rollback
Any failing step stops the run, keeps finished work, records the error (`status`). Rerun `apply` to resume:
each file is re-hashed; matching files are `verified-present`; a destination holding neither the stock nor
our sha256 is never overwritten (stop and report). depmod/initrd rerun when they did not complete.
`rollback --authorized` restores backups, removes files we added (only if still ours), reruns depmod and
restores the initrd backups.

### 5. After stage 14: flashing decision or artifact delivery
Ask the user for path A / B / C (`references/08-flash-integration.md` §0b). Whenever physical flashing is
skipped (B, C, or A without a usable flashing skill) build and verify the artifact ZIP with
`deliver.py package` / `verify-zip` (§0c): it is cut from this manifest, so it ships exactly what was verified here.

### Legacy: staged-copy mode
`stage.py rootfs-cmd` + `deploy_manifest.py build/verify` integrate into `<run>/Linux_for_Tegra/rootfs`
(a byte copy of the original). Use only if the user asks to keep the target BSP rootfs untouched.

## Fixed 2026-12-11
`plan --dtbo X --extlinux-overlay X` in one call was BLOCKED ("not planned/installed under /boot") because DTBO
entries are kind `device-tree` while the check looked for `dtbo`. Fixed in `rootfs_install.py` (+ unit test).
