# Stages 1-2: Base BSP initialization (mandatory gate)

Nothing target-specific (migration, DT porting, compilation, deployment) starts before this passes.
The BSP the user supplies is the target. Never pick one yourself; never mix kernel headers, build
outputs, OOT sources or modules from different BSPs.

## Input: locate the target BSP from the working directory (first step of every task)
`<run>` is chosen now (SKILL.md *Start*); `stage.py create` later accepts it while it holds only `reports/`,
`evidence/`, `logs/`.
```bash
python3 scripts/bsp_locate.py [--bsp <Linux_for_Tegra>] --json <run>/reports/bsp_locate.json
```
The user starts Claude Code in the directory that contains the target `Linux_for_Tegra/`. The script
uses the actual process working directory (canonical path): the cwd itself, `<cwd>/Linux_for_Tegra`, or a
`Linux_for_Tegra` up to 3 levels below. A candidate needs `source/` and a populated `rootfs/` (`etc/`).
Staging copies (`.porting-staging`) and trees inside a run dir are never candidates. Exit 0 FOUND (one
BSP), 3 AMBIGUOUS (ask the user which one), 2 NOT-FOUND (ask for the path; `--bsp`). Never fall back to a
path from an earlier run or a hardcoded location. Show `cwd`, `l4t`, `rootfs`, kernel release, OOT
module dir, depmod search order, DTBO activation mechanisms and initrd procedure in the first report.
The rootfs found here is the default integration destination (stage 14).
Without a target BSP: package inventory may run (stage 3-4); everything target-specific waits.

## Run
```bash
python3 scripts/bsp_init.py <BASE_BSP>/Linux_for_Tegra/source [--kernel-src D] [--kernel-out D] \
  [--toolchain <prefix>] [--soc <dir>] [--assume-l4t X.Y.Z] [--staging <run>/Linux_for_Tegra] \
  --json <run>/reports/bsp_init.json --md <run>/reports/bsp_init.md
```
Read-only. Exit 0 = PASS (analysis possible). Everything is discovered, nothing is assumed by name:

| Item | Discovered from |
|---|---|
| L4T release | `nv_tegra/nv_tegra_release`, `rootfs/etc/nv_tegra_release` (must agree). None ⇒ ambiguity; `--assume-l4t` is recorded as *user-supplied (unverified)* |
| JetPack | `reference-map.yaml` lookup of the detected L4T (label with evidence level; absent ⇒ NEW release) |
| Kernel source | `source/kernel_src_build_env.sh` `KERNEL_SRC_DIR`, else the only `source/kernel/*/Makefile` (any name: `kernel-jammy-src`, `kernel-noble`, …) |
| Kernel version / release / config | Makefile VERSION…; `include/config/kernel.release` in the build output (in-tree or any `O=` dir found under `source/`); `.config` (MODVERSIONS, MODULE_SIG[_FORCE/_ALL], LOCALVERSION, MEDIA…) |
| Image identity | `Linux_for_Tegra/kernel/Image` banner vs built Image vs `kernel.release` |
| NVIDIA OOT | `source/nvidia-oot` (Makefile, built .ko count, `Module.symvers`, vermagic), conftest output, `source/Makefile` targets, whether it forwards `$(MAKECMDGOALS)` |
| DT | `source/hardware/nvidia/<soc>/nv-public/overlay` for every SoC dir; several ⇒ choose with `--soc` from the package DT patch paths |
| Toolchain | `--toolchain`, else `x-tools` next to the BSP / in the workspace / `~`, else `$CROSS_COMPILE`; compared with the compiler in the kernel banner |
| Rootfs + install dirs | `rootfs/etc` present, apply_binaries marker, `lib/modules/<krel>` and where stock OOT modules live (e.g. `updates/` vs `kernel/`), `lib/firmware`; `bsp_locate.py` adds depmod search order, DTBO dirs/activation, initrd procedure |
| Flash infrastructure | board `.conf` count, `flash.sh`, `tools/kernel_flash/l4t_initrd_flash.sh`, `nvautoflash.sh`, `tools/l4t_update_initrd.sh`, `tools/l4t_create_default_user.sh`, `boardctl`, initrd files |

`capabilities` tells which later stages this BSP can serve: `analysis` (sources), `build` (built
kernel output + toolchain), `deploy` (rootfs with apply_binaries + kernel.release), `flash`
(confs + flash tools). A source-only BSP is valid for analysis; build/deploy are BLOCKED with a reason.

## Cross-checks (stop on mismatch)
- release files ↔ each other; kernel Makefile ↔ `kernel.release` ↔ `kernel/Image` banner ↔
  `rootfs/lib/modules/<krel>` ↔ OOT vermagic. Map entries are evidence only (warning if they differ).
- Directory and tarball names are never evidence of version.
Mismatch ⇒ FAIL; report and do not build.

## Carry forward
- Locally built Image ≠ `kernel/Image`: prove CRC compatibility with `modversions.py` and decide which
  Image is flashed (stage 16).
- `CONFIG_MODULE_SIG=y` without a signing key ⇒ rebuilt modules are unsigned (taint; fatal if
  SIG_FORCE or lockdown) — report it.
- Ambiguities: ask the user only for these (e.g. no release file, several kernel trees, several SoCs).

## Report block
`BASE BSP INITIALIZATION`: BSP root, source, target L4T (+source of the value), target JetPack
(label), kernel version/release, kernel source/output, config, OOT, DT overlay dir, toolchain,
rootfs/module layout, flash infra, capabilities, staging BSP, status. Unknown stays UNKNOWN.
