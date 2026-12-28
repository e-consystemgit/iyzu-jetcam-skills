# Stage 8 + 13: Device-tree porting, DTBO build, rootfs placement

Reference overlays come only from the **target** BSP:
`Linux_for_Tegra/source/hardware/nvidia/<soc>/nv-public/overlay/` (`<soc>` = the dir the package DT
patch touches; `bsp_init.py` lists all SoC dirs). Build commands, output dirs and base DTBs are
discovered from the target (its `source/Makefile`, DT build scripts and board `.conf` `DTB_FILE`). When the source-release overlay
tree is unavailable, say so; compare the customer DT against the target overlays and the target base
DTB instead (never copy a whole overlay from another release).

## Steps
```bash
D=<run>/package/<pkg>/Kernel/<...>_dtb.patch ; T=<BASE_BSP>/Linux_for_Tegra/source ; S=<run>/Linux_for_Tegra/source
python3 scripts/dt_tool.py analyze --patch $D --tree $T --kernel-src $T/kernel/<kdir> --json <run>/reports/dt_analysis.json
python3 scripts/oot_patch.py analyze --patch $D --tree $T --brief          # hunk statuses (Makefile list etc.)
python3 scripts/oot_patch.py snapshot --original $T --out <run>/baseline/dtb --from-patch $D
python3 scripts/oot_patch.py apply-hunks --patch $D --tree $S --new-files   # new .dts/.dtsi exactly as shipped
# manual: re-anchor rejected Makefile hunks (dtbo-y list) in $S
# if the package DT patch adds only .dts/.dtsi (no Makefile hunk), the target BSP does not build the overlay:
# add `dtbo-y += <overlay>.dtbo` to the target overlay Makefile next to the carrier's camera samples, then
# snapshot that Makefile into baseline/dtb and regen with --file <Makefile> --new-file <each new file>
# (snapshot --from-patch fails for an all-new-files patch: create baseline/dtb by hand)
python3 scripts/oot_patch.py regen --baseline <run>/baseline/dtb --tree $S --out <run>/patches/dtb/<product>_L4T<target>_dtb.patch --new-file <each new file>
python3 scripts/oot_patch.py verify --patch <that> --baseline <run>/baseline/dtb --tree $S
```

## What to compare (dt_tool analyze output)
- `#include` files resolve in the target include dirs; macros used are defined (patch or target).
- `&label` references not defined by the patch exist in target DT sources (e.g. `cam_i2c`, `gpio_aon`).
- `target-path`/node paths and unit addresses exist in the **target base DTB** (see `check`).
- Closest NVIDIA reference overlay for the same module/carrier: node skeleton differences. Treat
  differences as questions, not instructions, and check every node path against the target base DTB
  (observed: a target NVIDIA reference overlay hogged GPIOs under a controller node absent from the
  base DTB, while the customer's node existed — the customer's was kept; see known-cases.md).
- Preserve: sensor nodes/addresses, `mcu_fw_name`, lane count, `tegra_sinterface`, `lane_polarity`,
  `discontinuous_clk`, `pix_clk_hz`, mode tables, CSI/VI endpoint graph, I2C mux, GPIO expander
  (`ti,tca6424`) hogs, reset/boot GPIOs, regulators, `tegra-camera-platform` modules.
- Missing hardware facts (GPIO numbers, lanes, addresses) ⇒ blocker, never invent.
- **Root properties against the target's own samples** (`overlay-name`, `jetson-header-name`,
  `compatible`): open the target sample overlays for the same carrier/module (same filename prefix, e.g.
  `tegra234-p3767-camera-p3768-*.dts`) and the target Jetson-IO connector definitions
  (`rootfs/opt/nvidia/jetson-io/Headers/*.py`, first `HeaderDef` argument). `jetson-header-name` must be a
  name the **target** Jetson-IO defines; it changes between releases (observed: JP6 package overlays used
  `"Jetson 24pin CSI Connector"`, JP7.2 Jetson-IO and NVIDIA's P3768 camera samples use
  `"Jetson 22pin CSI Connector"`; with the old name the overlay builds, applies and boots via extlinux
  but is not listed by Jetson-IO). Take the name from the target samples, never from the package.
  `overlay-name` must not duplicate a stock overlay on the same header; `compatible` (usually a macro
  such as `JETSON_COMPATIBLE_P3768`) must include the board's base-DTB compatible.

## Build (BSP's own DT build)
```bash
python3 scripts/porting.py build --workspace <run> --cwd Linux_for_Tegra/source --stage dt --execute \
  --artifact <discovered dtbo output dir>/<overlay>.dtbo ... \
  --log <run>/logs/build-dtbs -- make <dt target> KERNEL_HEADERS=<kernel src> KERNEL_OUTPUT=<kernel out>
```
Find `<dt target>` and the output dir in the target `source/Makefile` / DT build scripts (example
observed: `dtbs` → `nvidia-dtbs`, output `build/nvidia-public/devicetree/generic-dtbs/`, using the
kernel's `scripts/dtc`). Grep the log for warnings on the new overlays and compare with warnings
NVIDIA's own overlays produce (e.g. `graph_child_address`, `label_is_string` are common to both).

## Check against the base DTB
```bash
python3 scripts/dt_tool.py check --fdtoverlay <L4T>/kernel/fdtoverlay \
  --dtbo <out>/<overlay>.dtbo --base <L4T>/kernel/dtb/<DTB_FILE of each supported board conf> [--base ...] \
  --expect <sensor_node@addr> --expect <fw name> --json <run>/reports/dt_check.json
```
Base DTBs = the `DTB_FILE` values of every board conf the package targets (`flash_plan.py
--board-conf X` prints them per conf). Always add `--target-l4t <target Linux_for_Tegra>` (and
`--ignore-peer '<glob of the package's own DTBOs>'` when older copies are already installed in the target):
it checks `jetson-header-name` against the target Jetson-IO headers and the target's stock overlays for the
same board (suggesting the target's name), duplicate `overlay-name`s, and `compatible` vs the base DTBs.
Pass = fdtoverlay rc 0 for every one, all `__fixups__` labels resolved, expected nodes present,
`created_subtrees` reviewed, no `jetson_io.problems`. After fixing a root property, rebuild the DTBs only
(`make dtbs`), re-run `check`, regenerate/patch-verify the DT patch, and re-place the DTBOs (re-install +
re-verify in the rootfs; reflash or copy to `/boot` on a running target — a user decision).

## Placement
Copy each DTBO to `<run>/rootfs-overlay/boot/` (→ `rootfs/boot/`) and to
`<run>/Linux_for_Tegra/kernel/dtb/`. Activation (extlinux `OVERLAYS`, `OVERLAY_DTB_FILE`, or
jetson-io on the target) is a user decision recorded in stage 16; check what the package's own
install script did (e.g. jetson-io `config-by-hardware.py -n 2="<overlay-name>"`) and offer that.
