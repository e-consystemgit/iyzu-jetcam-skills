---
name: iyzu-jetpack-migration
description: Use when a customer asks to port an e-con Systems Jetson camera release package (or just its camera driver) from one JetPack/L4T release to another, in either direction, e.g. "port the e-CAM212_CUONX L4T36.4.3 package to JetPack 7.2", "port my camera driver from JetPack 6.2 to 7.2", "move this driver back to 6.1". Initializes the user's target base BSP, discovers the package (driver/module patch, OOT patch, DTB patch, firmware, ISP files, libraries, apps), migrates OOT/module/DT patches against the target BSP source, integrates firmware and compatible userspace, builds and verifies modules and DTBOs in a staging BSP, installs them into the target BSP rootfs found from the working directory (sudo after authorization, depmod, initrd refresh, deployment manifest), hands flashing to NVIDIA's jetson-flash-image skill behind a Force Recovery Mode confirmation gate (or, when the user skips flashing, delivers a verified ZIP of the compiled deployment artifacts), and defines post-flash hardware validation.
license: "Apache-2.0"
compatibility: Claude Code on an x86_64 Ubuntu host with python3 (3.10 tested) and PyYAML; NVIDIA Jetson Linux BSP prepared by the user (JetPack 6.x / 7.x); NVIDIA jetson-flash-image skill for flashing.
metadata:
  display-name: IYZU_JetPack_Migration
  version: "1.0.0"
  release-date: "2026-12-22"
  author: e-con Systems
  vendor: e-con Systems
  homepage: https://www.e-consystems.com
  category: embedded-linux / camera-bsp
  platforms: NVIDIA Jetson (JetPack 6.x, 7.x)
---

# IYZU_JetPack_Migration: e-con camera package and driver porting (any JetPack/L4T → any JetPack/L4T)

Port a complete e-con camera release package (**Mode B**) or only a driver (**Mode A**) from the
release it was made for to the release of a BSP the user supplies. No source or target release is
built in: everything is discovered from the package and the BSP. The **target base BSP is the single
authority** for APIs, OOT source, DT, kernel, toolchain, build system, rootfs layout and flash tooling.
`reference-map.yaml` holds historical evidence with evidence levels; it never overrides detection.
Historical OOT patches are **patch-only evidence**, never a source baseline. File/dir names are labels.
They are **bundled** in `references/oot/` (`patch-index.json`, `scripts/oot_library.py`): no external OOT
repository, internal path or customer patch collection is needed. Selection is by evidence against the target
source (pre-image blobs), never by a matching version in a filename; a reference is never applied blindly to
another release, and adding a patch file never claims JetPack support.
**The library is optional, never a prerequisite.** The customer package's own OOT patch is always analysed
directly against the target BSP, with or without a matching reference. If it applies cleanly: validate and
continue. If it partly applies: migrate the failed hunks at their target locations. If APIs changed: read
the new implementation (`api_candidates`) and prepare the change for review. If there's not enough
information to migrate a change safely: stop that item and ask the developer the listed question
(`DEVELOPER-INTERVENTION-REQUIRED`); never guess. References only add evidence.

User guide (prerequisites, usage, outputs): `README.md`. Scripts: `scripts/` (Python stdlib + PyYAML; `python3 scripts/<x>.py -h`). Each stage has a
reference file; load it when entering the stage. Tests: `python3 tests/run_tests.py [--integration]`.

## Start: find the target BSP from the working directory
Choose the run id first: `RUN=${ECON_PORTING_WORKSPACE:-~/econ-porting-workspace}/staging/<product>-<target L4T>-<date>`.
Stage 0-4 outputs go to `$RUN/reports/` (and `evidence/`, `logs/`) before staging exists; `stage.py create`
accepts a run dir that holds only those.
The user starts Claude Code in the directory that holds the target `Linux_for_Tegra/`. First action of
every task: `python3 scripts/bsp_locate.py` (uses the real cwd; `--bsp` only for a path the user gave).
FOUND ⇒ that `Linux_for_Tegra` is the target and its `rootfs/` is the integration destination; show both
paths. AMBIGUOUS/NOT-FOUND ⇒ ask the user (the only question here). Never reuse an earlier run's BSP.
Also at the start of every run: `python3 scripts/deliver.py flash-check --run <run>` (flashing skill present,
complete, supports the target) and report the status; it never blocks the porting stages. Missing or
INCOMPLETE ⇒ it reports `install_offer` when a complete local copy of the bundle exists; ask the user for
permission, then `scripts/flash_skill_install.py --bundle <b> --authorized --by "<user's words>"` (the bundle's
own `setup.sh --workspace`; never overwrites, never `--force`) and revalidate. Declined/unavailable ⇒ offer
manual flashing or path C (verified artifact ZIP). Image generation and flashing are always delegated to the
validated NVIDIA skill, following its own prerequisites (target profile, EEPROM cross-check, default user,
confirm-resolution) — never a separate flashing procedure. Physical flashing needs the user's explicit
final confirmation.

## Workspace (outside the skill)
`$ECON_PORTING_WORKSPACE` or `--workspace`, default `~/econ-porting-workspace/`:
`bsps/ packages/ oot_references/ staging/<run-id>/ reports/ test_fixtures/ toolchains/`
(`oot_references/` is optional extra evidence; the bundled `references/oot/` library is always used).
BSPs, packages, builds and runs never go inside the skill directory. Moved trees are recorded with
`stage.py relocate`, never by rewriting evidence.

## Dependencies (details: `references/dependencies.md`; check with `scripts/deps.py` every session)
| Class | Examples | Missing ⇒ |
|---|---|---|
| Core migration (stages 1-10) | python3 + PyYAML, patch, diff, tar, readelf; target BSP sources | stop and ask |
| Optional builds (11-13, 15) | BSP kernel build output, cross toolchain, make, dtc/fdtoverlay | builds BLOCKED, analysis valid |
| Rootfs integration (14) | depmod, modprobe, qemu-aarch64-static, sudo + password route (askpass dialog / terminal), BSP initrd tool | `NEEDS-USER-SUDO` (one command) or BLOCKED |
| Image generation + flashing (16-18) | **external skill `jetson-flash-image`** (NVIDIA, complete incl. referenced files), lsusb, kit in Force Recovery Mode | missing/incomplete ⇒ notice + manual-flash option; artifact ZIP delivered |
| Hardware validation (19) | the flashed kit + v4l2/media/Argus tools | UNTESTED |
The flashing skill is never bundled or assumed from a previous session; it is rediscovered, read and
matched to the target before stage 16. An alternative flashing skill is used only if the user names it
and it passes the same inspection.

## Non-negotiable rules
- Never modify: customer packages/archives, `oot_references/`, bundled `references/oot/*.patch` (new files only,
  via `oot_library.py add`), the target BSP's `source/` (kernel, OOT,
  DT trees) or customer driver sources. Code edits and builds
  happen in `staging/<run-id>/`; shared read-only trees are guarded by `stage.py protect` / `check`.
- The target BSP `rootfs/` (plus `kernel/dtb/` DTBOs and the initrd outputs) is written **only** by
  `rootfs_install.py apply`, after the user authorized modifying that rootfs for the run, with a backup of
  every replaced file and a rollback.
- Never force-apply a patch. Every hunk gets an `oot_patch.py analyze` status and an explicit,
  evidenced decision. "Applied with fuzz/offset" is not success.
- Never claim a comparison against a historical NVIDIA source tree when only a patch existed.
- Never invent DT properties, GPIOs, lanes, firmware names, versions, board facts or test results.
  Missing hardware facts are blockers. Never rename or substitute firmware.
- Every discovered component is required until the user explicitly excludes it **for that run**
  (`components.py exclude`, reason recorded). Exclusions never carry over to other runs or packages and never
  disable userspace integration in general; excluded ≠ missing, and exclusion relaxes no check.
- ISP tuning: `*.isp` directly in the package `misc/` ⇒ required, installed unchanged to
  `<rootfs>/var/nvidia/nvcam/settings/`; none there ⇒ optional and absent (never substituted, never blocking).
  The active `camera_overrides.isp` is a copy of the file the user selected (`components.py isp-select`), never
  chosen by the skill.
- Never run customer install scripts without static review and the user's authorization.
- Never install source-release binaries (`.ko`, `.so`, apps, `Image`) without target ABI evidence
  (`verify_modules.py`, `modversions.py`, `userspace_abi.py`). Incompatible ⇒ BLOCKED + vendor report.
- Build success ≠ freshness ≠ hardware function. Report build and hardware results separately;
  hardware stays UNTESTED until run on a kit. One passing port does not prove other combinations.
- Privileged rootfs work: after authorization Claude runs it itself (`rootfs_install.py apply`: sudo with
  cached credentials, a desktop password dialog or a terminal prompt). Never ask for, read or store the
  password; never bypass authentication; no `chmod -R`/`chown -R`, no directory rsync onto the rootfs. Only
  if no password route exists: one command for the user, then `verify`. No network installs without the user.
- Do not stop after compiling when installation can be completed; never ask the user to copy modules,
  firmware or DTBOs, run depmod or refresh the initrd. Never report an install as done without `verify`.
- Flashing path is the user's choice (A flash / B image only / C neither), recorded per run; no decision or
  no explicit authorization means no flash. B and C never ask for Force Recovery Mode. If flashing is
  skipped, deliver the verified artifact ZIP (never excluded components, never the BSP/rootfs/sources).
- **Learn from every new error.** A problem the skill's references didn't already explain is not done when
  it is fixed: record it in the skill (see *Learning from new errors*) before the final report.
- **Flashing is never automatic.** This skill prepares and verifies; NVIDIA's `jetson-flash-image`
  flashes, only after the Force Recovery Mode gate in `references/08-flash-integration.md` is passed
  with the user's explicit confirmation in the same turn.

## Entry: choose the mode
| User provides | Mode | Do |
|---|---|---|
| Driver source/patch + "port the driver" | **A** | stages 1-2, 3-4 if it comes in a package, 5, 6 (+9 if a module patch), 11-12 for the driver; then report and ask whether to continue with OOT, DT, firmware, rootfs, flashing. |
| Package dir/archive + target BSP | **B** | every stage below in order, through verified rootfs integration (stage 14-15), without manual steps for the user. Ask only for facts discovery cannot give and for the rootfs-modification authorization. |
| Package, no target BSP | B (partial) | inventory and source-release analysis only (stages 3-4); ask for `<BASE_BSP>/Linux_for_Tegra/source`. |
Direction does not matter (older→newer, newer→older, same family, new release): the target BSP decides.

## Stage order (each gate must pass before the next)
| # | Stage | Gate / output | Reference |
|---|---|---|---|
| 0 | Locate target BSP + rootfs from the working dir | `bsp_locate.py` FOUND | `references/00-base-bsp-init.md` |
| 1-2 | Base BSP init: L4T, kernel, build output, OOT, DT, toolchain, rootfs, flash infra | `bsp_init.py` PASS + `capabilities` (analysis/build/deploy/flash) | `references/00-base-bsp-init.md` |
| 3-4 | Package discovery + source release from evidence | `pkg_discover.py` inventory, components, ambiguities | `references/01-package-discovery.md` |
| 5 | Staging run | `stage.py create --execute`, `protect` shared trees | `references/07-build-install.md` |
| 6 | Driver migration: classify, reference diff, API migration | `porting.py classify` + `api_scan.py` findings resolved with target-reference evidence | `references/02-driver-porting.md`, `references/driver-reference-map.yaml` |
| 7 | OOT patch migration | `oot_library.py report` (reference selection + migration report), per-hunk decisions, regenerated patch, `verify` PASS | `references/03-oot-migration.md`, `references/oot/README.md` |
| 8 | DT patch migration | regenerated patch, `dt_tool.py check` PASS on target base DTBs | `references/04-dt-porting.md` |
| 9 | Module patch integration | staged driver, regenerated module patch | `references/05-module-patch.md` |
| 10 | Firmware | `fw_tool.py` evidence chain + checksum | `references/06-firmware.md` |
| 10b | ISP files, libraries, apps; component register | `userspace_abi.py` COMPATIBLE or BLOCKED + vendor report; `components.py` decisions (required / excluded per run) | `references/06-firmware.md` §Userspace, §Component register |
| 11-13 | Build OOT + driver + DTBOs | fresh artifacts, `verify_modules.py` + `modversions.py` PASS | `references/07-build-install.md` |
| 14 | Install into the target rootfs: modules, firmware, DTBOs, compatible userspace, depmod, initrd | `rootfs_install.py plan` READY → user authorizes → `apply` → `verify` PASS + manifest | `references/07-build-install.md` |
| 15 | Validate | `stage.py check` (sources untouched); all reports PASS | `references/07-build-install.md` |
| 16a | Flashing skill check + user decision A/B/C | `deliver.py flash-check`, `deliver.py decide --by "<user's words>"` | `references/08-flash-integration.md` §0-0b |
| 16b | Artifact ZIP whenever physical flashing is skipped (B, C, A without usable skill) | `deliver.py package` + `verify-zip` PASS; report path + sha256 | `references/08-flash-integration.md` §0c |
| 16-17 | Flash readiness + hand-off, path A only (after 14 PASS and component blockers resolved) | `deps.py` finds a supported flashing skill; `flash_plan.py` READY-FOR-FLASH-SKILL; board facts confirmed | `references/dependencies.md`, `references/08-flash-integration.md` |
| 18 | Flash (jetson-flash-image) | only after the Force Recovery gate; report the tool's own result | `references/08-flash-integration.md` |
| 19 | Hardware validation on the kit | checklist with commands/output/status; on any FAIL debug top-down with the symptom table | `references/09-hw-validation.md`, `references/10-hw-debugging.md` |
Mark every stage **PASS / FAIL / BLOCKED / UNTESTED / SKIPPED(reason)**; never skip silently. A
missing optional component (no DT patch, no firmware, no libs) is SKIPPED(absent), not a failure.
Final report: `references/report-template.md`; example: `references/example-report-ecam212-jp72.md`;
observed facts (evidence, not rules): `references/known-cases.md`.

## Learning from new errors (every run, every stage)
Before debugging, look the symptom up: `references/10-hw-debugging.md` (symptom table) for kit failures,
`references/known-cases.md` and the stage reference for build/port failures. Follow a documented fix if one
matches. If none matches, debug top-down, then **update the skill once the fix is verified**. "Verified" means it works on the
kit or a gate passes; a guess is never recorded as a fix.

| New error was in | Add the check/fix to | Plus |
|---|---|---|
| Kit: I2C, probe, stream, capture, fps, image, kit access | `references/10-hw-debugging.md`: new symptom row in the table + section (symptom → cause → commands to confirm → fix → how to prove it) | dated case in `references/known-cases.md` |
| Driver API, OOT, DT, module patch, firmware | the stage reference (`02`…`06`) | dated case in `known-cases.md` |
| Build, install, rootfs, initrd, extlinux | `references/07-build-install.md` | dated case |
| Flash, recovery, boot | `references/08-flash-integration.md` | dated case |
| A gate script missed it or reported it wrongly | fix the script so the gate catches it next time | a unit test in `tests/` reproducing it |
| A manual check you had to script by hand (and would repeat) | a new helper in `scripts/` (stdlib, `-h` docstring), listed in *Helpers* | mention it in the reference section |

Rules for these updates:
- Record facts you observed: exact messages, the commands that showed them, the cause shown by evidence, and the fix with the proof it worked
  (sha256, test output). Write general steps with `<placeholders>`; the product, board, L4T and date go only in the
  `known-cases.md` entry. Unconfirmed causes are marked as hypotheses.
- Never copy customer source, passwords, user names or email addresses into the skill. Never edit bundled
  `references/oot/*.patch` (only `oot_library.py add`).
- Add to what's there; don't rewrite older cases. If a new case contradicts one, add the new evidence and
  say which conditions differ.
- Run `python3 tests/run_tests.py` after any script change; the report lists the skill files that changed
  (section "Skill updates from this run").

## Helpers
| Script | Purpose |
|---|---|
| `bsp_locate.py` | Target `Linux_for_Tegra` + rootfs from the working dir; kernel release, depmod order, OOT/firmware/DTBO dirs, initrd procedure |
| `components.py` | Per-run component register: `init`, `exclude`/`include` (explicit, recorded), `status` (INCLUDED / EXCLUDED / MISSING / PENDING-*) |
| `rootfs_install.py` | `plan` / `apply` (privileged worker, journaled, resumable, backups) / `verify` (check table + deployment manifest) / `status` / `rollback` |
| `bsp_init.py` | Base BSP gate: release files, kernel src/out/config (names discovered), OOT, DT dirs per SoC, toolchain, rootfs layout, flash tools, capabilities |
| `pkg_discover.py` | Safe extraction, inventory, patch kinds, components present/absent, firmware/ISP/libs/apps/scripts, md5, prebuilt vermagic, risky script lines |
| `stage.py` | `create` staging, `protect`/`check`, `relocate`, `rootfs-cmd` (printed privileged steps + rollback) |
| `oot_patch.py` | `scan-refs`, per-hunk `analyze`, `snapshot`, `apply-hunks` (refuses bundled reference patches unless EXACT-BASELINE), `regen`, `verify` (OOT, DT and module patches) |
| `oot_library.py` | bundled OOT library: `check` (sha256 + index), `select`, `report` (per-run OOT migration report + proposed patch), `add` / `attest` (developer-verified release label; moves `unverified/` → `L4T<ver>/`, bytes unchanged, no support change) / `validate` / `promote` (maintainers) |
| `api_scan.py` | Driver API check vs target headers: missing identifiers, struct members, i2c callbacks, Kconfig, framework |
| `dt_tool.py` | DT patch analysis vs target, `check` with fdtoverlay on base DTBs; `--target-l4t` also checks `jetson-header-name` / `overlay-name` / `compatible` against the target Jetson-IO headers and the target's own sample overlays |
| `fw_tool.py` | Firmware names from request_firmware + DT, install into overlay with checksum (no renames) |
| `userspace_abi.py` | `.so`/app NEEDED + symbol resolution vs target rootfs, replacement check, vendor report |
| `verify_modules.py` / `modversions.py` | arch, vermagic, deps, unresolved symbols, freshness / MODVERSIONS CRCs |
| `deploy_manifest.py` / `stage.py rootfs-cmd` | Legacy staged-copy integration (only if the user wants the target rootfs untouched) |
| `flash_skill_install.py` | user-authorized install of a complete local flashing-skill bundle via its own `setup.sh --workspace`; refuses to overwrite; revalidates |
| `deliver.py` | `flash-check` (flashing skill, this session; `install_offer` when a complete local bundle exists), `decide` (A/B/C, recorded), `package` / `verify-zip` (deterministic artifact ZIP from the verified manifest) |
| `deps.py` | Dependency check by class; discovers and inspects the external flashing skill; missing-dependency notice |
| `flash_plan.py` | Staged-image coherence + board facts + flashing-skill dependency + profile + Force Recovery gate; never flashes |
| `dt_probe_order.py` | merged (probe) child order of an overlay on a base DTB; `--compare` proves two overlays differ only in order (endpoint links by path) |
| `hw_sparm.py` | runs on the kit: exact VIDIOC_S_PARM num/den + G_PARM (e-con drivers match the denominator exactly; `v4l2-ctl --set-parm` sends 1000/N) |
| `selftest.py` | Quick helper self-test (`tests/run_tests.py` is the full suite) |
| `porting.py` | Stage-6 driver helpers: `intake` (identity + checksums), `classify` (framework/pixel evidence), `diff` (only the selected NVIDIA reference driver, `references/driver-reference-map.yaml`), freshness-checked `build` runner |
