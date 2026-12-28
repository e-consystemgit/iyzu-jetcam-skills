# Stages 16-18: Flash readiness, hand-off to `jetson-flash-image`, Force Recovery gate

Responsibilities are split. This skill never builds a flash command line or runs a flash tool.
| iyzu-jetpack-migration | jetson-flash-image (NVIDIA) |
|---|---|
| ported code, DT, modules, DTBOs, firmware, compatible userspace | resolve the target-platform profile |
| target rootfs integrated + `rootfs_install.py verify` PASS + deployment manifest | RCM detection, EEPROM cross-check vs profile |
| initramfs refreshed, `kernel/Image` mirror, artifacts verified | default-user staging prompt |
| board facts collected from the user, profile written for the hand-off | confirm-resolution gate, flash command, post-flash reset |
## 0. Flashing skill check (every run, every session)
`python3 scripts/deliver.py flash-check --run $RUN [--chip-family <fam>] [--boot-dev <dev>]` (same logic as
`deps.py` and `flash_plan.py` → `flash_skill_dependency`; never reuse an earlier session's result).
`jetson-flash-image` is an external dependency: SKILL.md found by `name:`, every referenced reference /
script / context file present, target chip family and boot medium documented, recovery + explicit
confirmation gates present; `supports_image_only` = it documents image generation without a DUT.
| Status | Meaning | Path A (flash) |
|---|---|---|
| `AVAILABLE` | complete, supports the target | use it |
| `INCOMPLETE` | found, referenced files/scripts missing (e.g. installed without its `context/`) | not used partially: show the notice + `install_hint`, offer manual flashing, deliver the ZIP |
| `BLOCKED-DEPENDENCY` | not installed | standard notice (`references/dependencies.md`), offer manual flashing, deliver the ZIP |
| `BLOCKED-UNSUPPORTED` | does not document this chip/medium/gates | same as missing |
A complete copy of the bundle that exists on disk but is not installed for Claude Code is reported as
`install_offer` (bundle root with `setup.sh` + `skills/<name>/SKILL.md`, all references resolved; search:
home directory, depth-limited and pruned, or `$ECON_FLASH_BUNDLE_SEARCH`). It is never used in place and never
installed without permission:
1. Ask the user whether to install it with its documented procedure (show `procedure` and `installs_into`).
2. Authorized ⇒ `python3 scripts/flash_skill_install.py --run $RUN --bundle <bundle> [--workspace <ws>]
   --authorized --by "<user's words + date>"`. It runs only the bundle's `setup.sh --workspace <ws>`
   (copies `skills/ context/ references/` into `<ws>/.claude`), refuses when `<ws>/.claude` already exists
   (never `--force`, nothing overwritten), checks `~/.claude/skills` is byte-identical afterwards and that only
   `<ws>/.claude` was added, then revalidates (`reports/flash_skill_install.json`, `flash_skill_check.json`).
3. Declined or no bundle ⇒ manual flashing option, or skip flashing (path C) with the verified ZIP (§0c).
A skill installed into `<ws>/.claude` is read by this session from that path; a new Claude Code session
started in `<ws>` also loads it natively.
Another flashing skill only if the user explicitly names it and it passes the same inspection. Never write
or run a substitute flashing procedure.

## 0b. The user's flashing decision (ask once per run; never infer)
```bash
python3 scripts/deliver.py decide --run $RUN --path A|B|C --by "<user's words, date>"
```
| Path | User says | Image generation | Physical flash | Force Recovery request | Output |
|---|---|---|---|---|---|
| A | generate the image and flash | through the AVAILABLE skill | only after §3 gate + the skill's own gates | yes (§3) | flashed kit (skill's result) |
| B | generate an image, do not flash | through the skill only if `supports_image_only`; otherwise report it as unavailable (no substitute) | skipped | **never** | image (if generated) + artifact ZIP |
| C | do not flash / no flashing workflow | skipped | skipped | **never** | artifact ZIP |
A without a usable skill ⇒ notice + manual-flash option + artifact ZIP. "Not now"/no authorization = no
flash: record C (or B if the user asked for an image) and deliver the ZIP. The decision file keeps history.

## 0c. Compiled artifact ZIP (whenever physical flashing is skipped)
```bash
python3 scripts/deliver.py package --run $RUN        # -> $RUN/output/artifacts/<product>_JP<x>_L4T<y>_binaries.zip (+ .sha256)
python3 scripts/deliver.py verify-zip --run $RUN
```
Contents = exactly the INSTALLED entries of `rootfs_install_manifest.json` for required, non-excluded
components, read from the original build/package outputs (sha256 must equal manifest source and installed
values), laid out by destination (`rootfs/<path>`, `Linux_for_Tegra/<path>`), plus `DEPLOYMENT_MANIFEST.json`
(destinations, sizes, sha256, replaced stock sha256, kernel release, L4T/JetPack, excluded components),
`README.md` (install on a running kit / into a host BSP, compatibility notes: kernel release, unsigned
modules, overlay activation) and `SHA256SUMS`. Never the BSP, rootfs, build tree, sources or excluded
components. Refused when rootfs verify is not PASS, a source changed, or required components are missing /
pending (unless `--allow-incomplete`, stated in the README). Deterministic: rebuilding gives the same sha256.
Report the ZIP path and sha256.
The flash skill expects a promoted image (NVIDIA's promote leg keeps `kernel/Image` ==
`rootfs/boot/Image` and refreshes the initramfs after module changes); `rootfs_install.py apply` +
`verify` provide the same guarantees for the target BSP found from the working directory (legacy
staged-copy runs: `stage.py rootfs-cmd` + `deploy_manifest.py verify`). Start only after stage 14 PASS.
Image generation/flashing also waits while the run's component register (`components.py status`) has
blockers (MISSING / PENDING-COMPATIBILITY / PENDING-INSTALL). Components the user excluded for this run do
not block; list them with their reasons when presenting the gate (state what will not work).

## 1. Board facts (ask; never guess)
Module part number/SKU (e.g. from the module label or `/proc/device-tree/chosen/ids` on a running
kit), carrier (reference devkit or custom), storage/boot device, board `.conf` (NVIDIA platform
catalogue for module + carrier; must exist in the staged L4T), which kernel Image is flashed,
overlay activation (jetson-io after first boot | extlinux `OVERLAYS` | flash-conf `OVERLAY_DTB_FILE`).

## 2. Readiness + profile
```bash
python3 scripts/flash_plan.py --run $RUN --kernel-release <krel> --board-conf <conf w/o .conf> \
  --boot-dev <dev> --module <PN> --carrier <PN> --overlay-activation <method> \
  --dtbo <x.dtbo> --firmware <fw> [--write-profile [--activate]] [--probe-usb] --json $RUN/reports/flash_plan.json
```
Checks the image (`integration_mode` target-bsp: `rootfs_install_verify.json` PASS + manifest; staged-copy: staging marker + deploy verify; both: rootfs + apply_binaries,
Image release + mirror, initramfs newer than the module merge, DTBOs, firmware, extlinux OVERLAYS if
chosen), resolves the `.conf` chain (DTB_FILE, EMMC_CFG, OVERLAY_DTB_FILE per branch), derives chip
family, the NVIDIA flow-tool matrix entry and the RCM USB id, lists missing user facts.
`--write-profile` writes `<workspace>/target-platform/<run>.yaml` (`reference_devkit` + `bsp_image.root_path`
= the run dir) in NVIDIA's profile shape; `active_target.yml` is only pointed at it with `--activate`
after the user confirmed the facts. `--probe-usb` runs the read-only `lsusb -d 0955:`.
Status `READY-FOR-FLASH-SKILL`, `BLOCKED` (image/board facts), or `BLOCKED-DEPENDENCY` /
`BLOCKED-UNSUPPORTED` (flashing skill); `executed` is always false.

## 3. Mandatory pre-flash acknowledgement and Force Recovery Mode gate (path A only)
Never for paths B or C. Run this sequence every time for A, also in automated or unattended workflows:
1. Image preparation and every pre-flash check above are complete (status READY-FOR-FLASH-SKILL).
2. Show the target kit details: module, carrier board, storage device, staged image path
   (the integrated `Linux_for_Tegra` from `flash_plan.json` `staged_l4t`), kernel Image sha256, deployment manifest path, remaining risks
   (blocked userspace components, unsigned modules, untested hardware).
3. State clearly: flashing is destructive; it rewrites boot firmware and may erase all data on the
   target storage.
4. Tell the user to put the kit into **Force Recovery Mode** with the procedure for that carrier
   (reference devkits: hold/jumper the recovery (REC/FC REC) pin to GND while powering on or pressing
   reset; or the in-tree `tools/board_automation/boardctl -t <target from boardctl -h> recovery`).
5. Ask the user to verify: the correct kit is connected over the flashing USB port; the kit is in
   Force Recovery Mode; the host detects it (`lsusb -d 0955:` shows the chip family's recovery id,
   e.g. `0955:7x23` for T234, `0955:7026` for T264).
6. Ask for an explicit acknowledgement that covers all of: correct kit connected, in Force Recovery
   Mode, data loss understood, flash authorized.
Do not execute, invoke or start any flash operation until that confirmation arrives in the user's own
reply. A connected cable is not Force Recovery Mode. Device not detected ⇒ stop and troubleshoot
(cable/port, button sequence, power, `dmesg -w` on the host); do not continue. Approval does not
carry over to a different kit, storage, conf or image.

## 3b. Delegated image generation (NVIDIA skill prerequisites, in its order)
Follow the validated skill's SKILL.md and its references literally; nothing here replaces them. For
`jetson-flash-image` that is: an active target profile (`<ws>/target-platform/`, authored per
`jetson-init-target` from the catalogue: product index + flash-conf variant asked; `bsp_image` per
`jetson-init-image` with `root_path` = the target BSP's parent when it is not `<ws>/Image`); the flash conf;
`<boot-dev>` from the user (USB pendrive ⇒ `--external-device sda1`, NVMe ⇒ `nvme0n1p1`) and the flow tool
from its matrix; preflight 5.1 (bsp_image readiness), 5.2 (RCM `lsusb`), 5.3 EEPROM read
(`nvautoflash.sh --print_boardid`, read-only; refuse on real non-empty mismatch), 5.4 default user (ask,
`l4t_create_default_user.sh`). The DTBO activation the user chose is integrated first
(`rootfs_install.py plan --extend --extlinux-overlay <dtbo> --extlinux-fdt <DTB_FILE>`; backup + rollback;
OVERLAYS without FDT is not applied by UEFI). If `--flash-only` with a pre-generated image fails in RCM boot at
`Sending mb1` (USB write timeout) while `--print_boardid` works on the same cable/port, stop (no auto-retry)
and, after the user re-enters recovery, propose the single-pass command (no `--no-flash`/`--flash-only`;
observed on R39.2.0 Orin Nano: 3 `--flash-only` failures, single pass succeeded). Image generation may run
as `l4t_initrd_flash.sh --no-flash <same args>` (writes nothing to the kit) so the final gate can show a
built image; the flash is then the same command with `--flash-only`. Re-run `rootfs_install.py verify`
after generation (the tools may edit the rootfs). Record logs under `<run>/reports/`.

## 4. Flash (only after the gate)
Invoke the flashing skill reported by `flash_skill_dependency.use` (default `jetson-flash-image`). It runs its own preflight (RCM, EEPROM vs profile, default user) and its
own confirm-resolution gate, then builds and runs the command from the resolved profile. Report the
tool's own success/failure and log path; save the log to `<run>/logs/flash/`. On error: report
verbatim, no destructive retry without new approval.

## Stale RCM session (observed 2026-12-11)
Symptom: `lsusb -d 0955:` shows the kit in RCM, but `nvautoflash.sh --print_boardid` exits 14 with
`ERROR: might be timeout in USB write` / `--- Error: Reading board information failed.`
Cause: the kit sat in RCM for a long time (here about 1 h, across the rootfs install); the BootROM session no longer
accepts the RCM payload. A connected `0955:7x23` device does not prove a usable RCM session.
Confirm: same USB device number and same `stat -c %y /sys/bus/usb/devices/<port>/devnum` timestamp as before the
user's "re-entered recovery". A real re-entry enumerates as a new device number with a new timestamp.
Fix: full power removal (DC unplugged), REC to GND, power on, release; check that a new device number appears, then
repeat `--print_boardid` (read-only). Never flash on a failed EEPROM read; never retry automatically.
`ERROR: failed to read rcm_state` is printed on successful reads too: not a failure by itself.
Tip: do the EEPROM read as close to the flash as possible (after install/user staging), not before long host steps.
`flash_plan.py --dtbo` accepts a build path and `--firmware` a `lib/firmware/` prefix (fixed 2026-12-11, unit test).
