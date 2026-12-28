# Stage 10: Firmware integration

```bash
python3 scripts/fw_tool.py discover --driver <staging>/source/sensor_driver/<product> \
  --dt <staging>/source/hardware/nvidia/<soc>/nv-public/overlay --package <run>/package/<pkg> \
  --rootfs <ORIGINAL L4T>/rootfs --json <run>/reports/firmware_discovery.json
python3 scripts/fw_tool.py install --run <run> --file <pkg>/Firmware/<name> --name <exact requested name>
```
- Evidence chain required: `request_firmware(..., name|var, ...)` call → if `var`, the property the
  driver reads (`of_property_read_string(node, "mcu_fw_name", ...)`) → value in the **migrated** DT →
  package file with that exact basename. Destination `/lib/firmware/<name>` (no subdir unless the
  name contains one).
- `install` copies into `<run>/rootfs-overlay/lib/firmware/`, refuses renames and refuses to overwrite
  a different file; checksums are recorded in `reports/firmware_install.json`.
- If the original rootfs already has a file of that name with different content: stop and ask.
- Installation into the target rootfs is `rootfs_install.py plan --firmware <package file>` (+ apply/verify,
  `references/07-build-install.md`): it re-checks the name against this discovery and the package sha256.
- Never substitute another sensor's firmware. Text (Intel-HEX) firmware is normal for e-con MCUs.
- Availability on target is verified after flashing: `ls -l /lib/firmware/<name>`, `sha256sum`, and
  dmesg firmware load messages (stage 19).

## Userspace: ISP files, libraries, applications (stage 10b)
```bash
python3 scripts/userspace_abi.py <pkg>/misc [<pkg>/<app bins>] --target-rootfs <ORIGINAL L4T>/rootfs \
  --extra-lib-dir <pkg>/misc --vendor e-con --json <run>/reports/userspace_abi.json --md <run>/reports/userspace_abi.md
```
- Per ELF: arch, DT_NEEDED closure in the target rootfs, every strong undefined symbol resolved (with
  symbol versions) by the target libraries, GLIBC/GLIBCXX requirements.
- Replacement check: if the binary would replace a target file with the same name, every target
  library that NEEDs it must still find the symbols it imports today. A library that loads fine can
  still break NVIDIA consumers (observed: a source-release `libnvcamerautils.so` dropped a symbol the
  target `libnvargus.so` imports).
- BLOCKED ⇒ not deployed; `userspace_abi.md` is the dependency request to send the vendor
  (target-release builds needed). The component stays **PENDING-COMPATIBILITY** (a blocker) in the run's
  register until a compatible build arrives, unless the user explicitly excludes it for this run (below).
- Install of compatible userspace (libraries, ISP tuning, apps, runtime scripts) is part of stage 14:
  `rootfs_install.py plan --userspace <file>=<dest under rootfs>[:<mode>]` (ELF ⇒ needs COMPATIBLE for that
  sha256; overwriting a stock file ⇒ `--replace-any file:<name>`, backed up; same apply/verify/rollback).
- ISP tuning files: only `*.isp` **directly inside the package's `misc/` dir** count. Each one is a required
  deployment artifact (`isp-tuning:<name>`, unless the user excludes it for the run), installed unchanged
  under its own name to `<target rootfs>/var/nvidia/nvcam/settings/` (directory created if absent;
  root:root 0644; sha256 verified; existing different file ⇒ backup + `--replace-any file:<name>` only with
  the user's authorization). No `misc/*.isp` ⇒ the optional component is absent: not missing, not pending,
  not blocking (register note only). Never take `.isp` files from other dirs as substitutes, never rename,
  never make ISP tuning mandatory for packages that do not ship it.
- Active override: NVIDIA's camera core loads `var/nvidia/nvcam/settings/camera_overrides.isp`. Packages often
  ship per-platform files (`camera_overrides_<platform>.isp`). Ask the user which one matches their board, then
  `components.py isp-select --run <run> --component isp-tuning:<name> --by "<user's words>"`: `rootfs_install.py
  plan` additionally installs an unchanged copy of it as `camera_overrides.isp` (the original keeps its own name;
  same sha256 check, backup + `--replace-any file:camera_overrides.isp` if one exists). Never select one yourself
  (not even if all candidates are identical) and never rename the shipped file. A package that already ships
  `camera_overrides.isp` needs no selection. No selection ⇒ the overrides are installed but not active: report it.
  Re-selecting another file with identical sha256 after install (e.g. the board turned out to be a
  different platform) re-attributes the installed `camera_overrides.isp` (recorded in `reattributed`) without
  reinstalling; different content ⇒ blocked until the installed one is rolled back.
- Applications: prebuilt binaries → `userspace_abi.py`; sources → rebuild against the target SDK
  (on the kit or a target sysroot) and mark UNTESTED until run. Runtime scripts (clock tools etc.)
  are reviewed statically and run only by the user on the kit.

## Per-run component register (inclusion / exclusion)
```bash
python3 scripts/components.py init --run <run>                 # after pkg_discover (+ again after rootfs_install plan)
python3 scripts/components.py exclude --run <run> --component library:<name> --reason "<user's reason>" --by "user <date>"
python3 scripts/components.py include --run <run> --component <id> --by "user <date>"
python3 scripts/components.py status --run <run> --json <run>/reports/components.json --md <run>/reports/components.md
```
`<run>/components.json` lists every package component (`<category>:<file>`, categories kernel-module,
device-tree, firmware, library, isp-tuning, application, runtime-script, installer-script) with a decision:
`required` (default for everything discovered) or `excluded` (only on the user's explicit instruction, with
reason, decider and time; history kept). States: INCLUDED, EXCLUDED, MISSING, PENDING-COMPATIBILITY,
PENDING-INSTALL, NOT-DEPLOYED (customer installer scripts; never run). Blockers = MISSING + PENDING-*.
- An exclusion is a decision of **one run** for **one package**: it lives in that run's register only.
  Never copy it to other runs, never add it to the skill defaults, never infer it from another package.
- Excluded components are not installed (`rootfs_install.py plan` refuses them), not reported as missing,
  and do not block flash readiness; they stay listed with the reason in the manifest and the report.
- Exclusion never relaxes checks on what *is* installed (ABI, checksums, backups, authorization).
