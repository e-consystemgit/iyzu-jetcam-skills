# IYZU_JetPack_Migration — user guide

Skill directory: `iyzu-jetpack-migration`.

**Prerequisite:** NVIDIA's `jetson-flash-image` skill must be installed separately.

A Claude Code skill that ports an e-con Systems Jetson camera release package (or only its camera
driver) from the JetPack/L4T release it was made for to the release of a BSP you supply. It works in
either direction (older → newer, newer → older, same family). Example request:

> Port the e-CAM212_CUONX JetPack6.1 package to JetPack 7.2.

What the skill does, end to end:

1. Finds and checks your target BSP (`Linux_for_Tegra`).
2. Discovers everything in the package: driver/module patch, OOT patch, DT patch, firmware, ISP files,
   libraries, apps, install scripts.
3. Migrates the driver, the OOT patch and the device-tree overlays to the target BSP source, hunk by
   hunk, with evidence for every decision.
4. Builds the modules and DTBOs in a staging copy and verifies them.
5. Installs the verified modules, firmware, DTBOs and ISP files into the target BSP rootfs (with your
   authorization, backups and rollback), refreshes depmod and the initrd.
6. Hands image generation and flashing to NVIDIA's `jetson-flash-image` skill, behind a Force
   Recovery Mode confirmation gate — or, if you skip flashing, delivers a verified ZIP of the artifacts.
7. Gives you a post-flash hardware validation checklist.

`SKILL.md` is the instruction file Claude follows; this README is for people.

**Version 1.0.0** (2026-12-22) · e-con Systems · Apache License 2.0, see `LICENSE.txt` and `NOTICE`.
Third-party components (including the GPL-2.0 OOT reference patches): `THIRD_PARTY_NOTICES.md`.
Release history: `CHANGELOG.md`. Installed version: `cat ~/.claude/skills/iyzu-jetpack-migration/VERSION`.

---

## 1. Prerequisites

### 1.1 Host PC
| Item | Requirement |
|---|---|
| OS | x86_64 Linux host supported by NVIDIA for the target Jetson Linux release (Ubuntu) |
| Claude Code | installed and logged in |
| Disk | room for the BSP (one fully prepared JetPack 7.2 BSP measured ~39 GB) plus ~3 GB per porting run |
| Python | python3 (3.10 tested) with PyYAML |
| sudo | an account with sudo rights; a desktop session is recommended so the password can be typed into a system dialog (`zenity`, `kdialog` or `ssh-askpass`). Claude never asks for, sees or stores the password |
| USB | a USB data cable to the Jetson's recovery USB-C port (only for flashing) |

### 1.2 Host tools (by stage)
| Needed for | Tools | If missing |
|---|---|---|
| Migration (always) | `patch`, `diff`, `tar`, `readelf` | the skill stops and asks you to install them |
| Building modules/DTBOs | `make`, the aarch64 cross toolchain for the target release, `dtc`, `fdtoverlay` (or the BSP's), `modinfo`, cross `nm`/`objcopy` | build stages BLOCKED; analysis still valid |
| Installing into the rootfs | `depmod`, `modprobe`, `qemu-aarch64-static` (for the BSP's initrd tool), `sudo` | `NEEDS-USER-SUDO` or BLOCKED |
| Flashing | `lsusb`, the NVIDIA `jetson-flash-image` skill (§1.5) | flashing paused; ZIP delivered instead |

Check them any time with:
```bash
python3 ~/.claude/skills/iyzu-jetpack-migration/scripts/deps.py
```

### 1.3 Target BSP (prepared by you)
The target BSP is the single authority: APIs, OOT sources, device tree, kernel, toolchain, rootfs and
flash tools all come from it. Prepare it the way NVIDIA's Developer Guide for that release describes:

1. Extract the Jetson Linux driver package → `Linux_for_Tegra/`.
2. Extract the sample root filesystem into `Linux_for_Tegra/rootfs/` and run `sudo ./apply_binaries.sh`.
3. Extract the public sources into `Linux_for_Tegra/source/` (kernel, `nvidia-oot`, `hardware/` DT trees).
4. Build the kernel and the NVIDIA OOT modules once with the release's cross toolchain, so the build
   output (`kernel.release`, `Module.symvers`) exists. Without it the skill can still analyse and
   migrate, but cannot build.

The skill checks all of this itself (`bsp_init.py`) and reports what the BSP can be used for:
`analysis`, `build`, `deploy`, `flash`. Mismatches (release files, kernel version, module vermagic)
stop the run.

### 1.4 The e-con package
The release package (directory or archive) as delivered by e-con, e.g.
`e-CAM212_CUONX_JETSON_ONX_ONANO_L4T36.4.3_..._R02`. The skill never modifies it; it copies what it needs
into a staging run. For a driver-only port, the driver source or patch is enough (Mode A).

### 1.5 NVIDIA `jetson-flash-image` skill (prerequisite)
**Install this skill before you use `iyzu-jetpack-migration`.** It is a separate NVIDIA skill, is not
included in our repository and is **never downloaded automatically**. It is required for image
generation and flashing. Without it the port still runs, but flashing is paused.

Official source: <https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills>

Install the complete bundle into the workspace you will use for porting (default
`~/econ-porting-workspace`):
```bash
git clone https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills.git
cd jetson-bsp-skills
mkdir -p ~/econ-porting-workspace
./setup.sh --workspace ~/econ-porting-workspace
```
Then start Claude Code from that workspace (`cd ~/econ-porting-workspace && claude`).

- Install the whole bundle, not only the `jetson-flash-image` folder: the skill needs the bundle's shared
  `context/` files, and a partial copy is reported as `INCOMPLETE` and not used.
- `setup.sh` stops if `<workspace>/.claude` already exists. Do not add `--force` unless you are sure: it
  deletes that whole folder, including any other skills and settings in it.
- Check the result with the `deps.py` command in §1.2.

Flashing is always done by NVIDIA's `jetson-flash-image` skill (from the NVIDIA jetson BSP skills
bundle), never by a separate procedure. At the start of every run the skill checks whether it is
installed and complete:

- **Installed and complete** → used for image generation and flashing.
- **Missing/incomplete, but a complete local copy of the bundle exists** → you are asked for permission;
  it is installed with the bundle's own `setup.sh --workspace <workspace>`. Nothing existing is
  overwritten.
- **Not available** → you are shown where to get it; meanwhile you can flash manually or receive the verified artifact ZIP.

Flashing also needs a target-platform profile for your board in `<workspace>/target-platform/`; the
NVIDIA skill creates or asks for it.

### 1.6 The Jetson kit (only for flashing and hardware validation)
- Carrier + module you will flash (the skill reads its EEPROM in recovery mode and compares it with
  the profile).
- Boot medium (eMMC/NVMe/USB drive) connected to the kit.
- A way to enter Force Recovery Mode (recovery jumper/button + power cycle).
- The camera module connected to the camera connector you will configure.

---

## 2. Installing the skill
The skill is delivered in the e-con Systems Git repository
<https://github.com/e-consystemgit/iyzu-jetcam-skills.git>. It holds the skill directory,
`iyzu-jetpack-migration/`, which includes the driver porting workflow. Install the
prerequisites in §1 first, including NVIDIA's `jetson-flash-image` skill (§1.5). The directory must sit directly in `~/.claude/skills/` (user-wide) or
`<project>/.claude/skills/` (one project):
```bash
git clone https://github.com/e-consystemgit/iyzu-jetcam-skills.git
cd iyzu-jetcam-skills
cd iyzu-jetpack-migration
mkdir -p ~/.claude/skills/iyzu-jetpack-migration
cp -r . ~/.claude/skills/iyzu-jetpack-migration/
python3 -m pip install --user pyyaml                      # if PyYAML is missing
```
`iyzu-jetpack-migration/MANIFEST.sha256` lists a checksum for every file. Check it with
`cd ~/.claude/skills && sha256sum -c iyzu-jetpack-migration/MANIFEST.sha256`. To upgrade, remove the
previously installed version of this skill first, then run `git pull` in your clone and copy the
directory again. Verify:
```bash
python3 ~/.claude/skills/iyzu-jetpack-migration/tests/run_tests.py          # unit tests, ~1 min
python3 ~/.claude/skills/iyzu-jetpack-migration/scripts/selftest.py
```

## 3. Workspace layout
Everything the skill produces lives outside the skill, in a workspace
(`$ECON_PORTING_WORKSPACE`, default `~/econ-porting-workspace/`):
```
bsps/            your BSPs (any layout; the run uses the one you start in)
packages/        e-con packages
staging/<run>/   one directory per porting run (copies, patches, builds, reports, backups)
target-platform/ board profiles for the NVIDIA flashing skill
oot_references/  optional extra OOT patches (the skill ships its own library)
.claude/         NVIDIA flashing skill bundle, if installed per workspace
```

---

## 4. How to use it

### 4.1 Start in the target BSP
Open a terminal in the directory that contains the target `Linux_for_Tegra/` (or inside it) and
start Claude Code there. The skill locates the BSP from the working directory; if it finds none or
several, it asks.

### 4.2 Ask for the port
Examples:
- `Port the package in ~/econ-porting-workspace/packages/<package> to this BSP.`
- `Port the e-CAM212_CUONX L4T36.4.3 package to JetPack 7.2.`
- `Port only the camera driver from <path> to this BSP.` (Mode A)
- `Port this package back to 6.1.` (any direction)

### 4.3 What you will be asked (and nothing else)
The skill discovers everything it can. It asks only for:

| When | Question |
|---|---|
| Start | which BSP, if none or several are found |
| Discovery | hardware facts that are not in the package (never guessed) |
| OOT migration | developer questions for changes it cannot migrate safely (`DEVELOPER-INTERVENTION-REQUIRED`) |
| Components | whether to exclude a component for this run (only if you want to) and which `*.isp` file becomes the active `camera_overrides.isp` |
| Rootfs install | authorization to modify the target BSP rootfs (sudo password typed into the system dialog) |
| Overlay activation | which overlay/lane configuration to activate |
| Flashing | path **A** flash / **B** image only / **C** neither; board, storage, default user; then, with the kit in Force Recovery Mode, a final confirmation of the printed board + storage target |

### 4.4 Stages and gates
| # | Stage | Result |
|---|---|---|
| 0-2 | Locate + initialize target BSP | L4T, kernel, toolchain, OOT, DT, rootfs, flash tools; capabilities |
| 3-4 | Package discovery | inventory, components, source release (from evidence, not file names) |
| 5 | Staging run | `staging/<run>/` |
| 6 | Driver API migration | API differences resolved against the target headers |
| 7 | OOT patch migration | customer patch analysed against the target; bundled references as evidence; migration report |
| 8 | DT overlay migration | overlays ported; checked with `fdtoverlay` on every base DTB and against the target's Jetson-IO |
| 9-10b | Module patch, firmware, ISP files, libraries, apps | evidence chain + ABI checks |
| 11-13 | Build | fresh modules + DTBOs, vermagic/CRC/symbol checks |
| 14-15 | Install into the target rootfs | backups, depmod, initrd refresh, `verify` PASS, deployment manifest |
| 16 | Flash decision / ZIP | A/B/C; ZIP whenever flashing is skipped |
| 17-18 | Flash (NVIDIA skill) | only after the Force Recovery gate and your confirmation |
| 19 | Hardware validation | checklist run on the kit |

Every stage ends **PASS / FAIL / BLOCKED / UNTESTED / SKIPPED(reason)**. Build success, migration
completeness and hardware function are always reported separately.

### 4.5 OOT patches for a new JetPack release
The customer's own OOT patch is always analysed directly against the target BSP; the bundled
reference library (`references/oot/`) only adds evidence and is never required. Outcomes:
`INTEGRATED`, `APPLIES-CLEAN` (validated and continued), `PARTIAL` (failed hunks listed with target
file/function/line; API changes with suggested replacements), `DEVELOPER-INTERVENTION-REQUIRED`
(specific questions; nothing guessed). A proposed patch is written for review, never applied
automatically. No release is ever marked "supported" automatically.
Details: `references/03-oot-migration.md`, `references/oot/README.md`.

### 4.6 Flashing
- The skill prepares and verifies; NVIDIA's `jetson-flash-image` generates the image and flashes.
- Preflight before any write: image readiness, kit detected in recovery (`0955:7x23` for Orin), EEPROM
  read and compared with the profile, default user.
- You see the resolved board, boot device and what will be erased, and must confirm in that turn.
- USB-boot example (Orin Nano devkit): QSPI bootloader + external drive `sda1`, `BootOrderUsb.dtbo`.

### 4.7 After flashing: activate and validate the camera
Recommended activation on the kit (what most e-con install scripts do):
```bash
sudo /opt/nvidia/jetson-io/config-by-hardware.py -l                       # overlay must be listed
sudo /opt/nvidia/jetson-io/config-by-hardware.py -n 2="<overlay-name>"    # e.g. "Jetson Camera EIMX662 2lane"
sudo reboot
```
Then check: camera nodes in `/proc/device-tree`, driver probe messages in `dmesg`, `/dev/video*`,
`v4l2-ctl --list-formats-ext`, a capture. Full checklist: `references/09-hw-validation.md`.

---

## 5. Outputs (per run, `staging/<run>/`)
| Path | Content |
|---|---|
| `reports/INTEGRATION_REPORT.md` | the full report: every stage, decision and result |
| `reports/oot_migration_report.md` | OOT migration (customer patch first, references second) |
| `patches/{oot,dtb,module}/` | regenerated patches for the target release (apply with zero fuzz) |
| `proposed/oot/` | proposed changes for developer review (never applied) |
| `reports/rootfs_install_{plan,verify,manifest}.json` | what was installed where, checksums, backups |
| `reports/flash_resolution.json`, `flash*.log` | flash decision, preflight, flash logs |
| `output/artifacts/<product>_JP<x>_L4T<y>_binaries.zip` (+ `.sha256`, `reports/delivery.json`) | verified artifact ZIP when flashing is skipped |
| `backup/` | originals of anything the run changed |

---

## 6. Safety guarantees
- Never modifies the customer package, the target BSP's `source/`, or the bundled reference patches.
- The target rootfs is written only after your authorization, with a backup of every replaced file and
  a rollback (`rootfs_install.py rollback`).
- No patch is force-applied; every hunk has a recorded status and decision.
- Never invents DT properties, GPIOs, lanes, firmware names, versions or test results.
- Never installs prebuilt binaries without target ABI evidence.
- Never flashes without the Force Recovery gate and your explicit confirmation; no automatic retries.
- Never asks for, reads or stores your password; no recursive permission changes on the rootfs.

---

## 7. Troubleshooting (observed cases)
| Symptom | Cause | Fix |
|---|---|---|
| Overlay builds and flashes, but Jetson-IO does not list it | `jetson-header-name` from the old release (e.g. JP6 `"Jetson 24pin CSI Connector"`); JP7.2 uses `"Jetson 22pin CSI Connector"` | take the name from the target's sample overlays; `dt_tool.py check --target-l4t` catches it |
| Overlay file in `/boot`, OVERLAYS line present, but no camera nodes / `/dev/video*` | extlinux label has `OVERLAYS` but no `FDT` | activate with Jetson-IO, or `rootfs_install.py plan --extlinux-overlay <dtbo> --extlinux-fdt <DTB_FILE>` |
| `--flash-only` fails at `Sending mb1` (USB write timeout), board-ID read works | pre-generated image rejected in RCM boot | stop, re-enter recovery, run the single-pass flash (same command without `--no-flash`/`--flash-only`) |
| SSH to `192.168.55.1` shows a different host key right after a kit reboot | the USB network link is not up yet and another host answers on that address | wait for the host's USB interface (192.168.55.100) to come back; never accept a changed key blindly |
| Flashing skill reported INCOMPLETE | referenced files of the bundle missing | accept the install offer for a complete local bundle, or flash manually / take the ZIP |

More: `references/known-cases.md`.

---

## 8. For maintainers
- Tests: `python3 tests/run_tests.py [--integration]`; quick check: `python3 scripts/selftest.py`.
- Releasing: bump `VERSION`, `metadata.version` in both `SKILL.md` files, the version line in
  `LICENSE.txt` and add a `CHANGELOG.md` entry. Then run `python3 tools/build_release.py`. It checks
  that these match, runs the tests, scans for internal paths and writes
  `~/econ-skill-releases/iyzu-jetpack-migration-v<ver>.zip` with a `.sha256` file. `tools/` is not shipped.
- User manual: after changing `README.md`, run `python3 tools/render_manual.py` to regenerate
  `iyzu-jetpack-migration-user-guide.pdf` (needs markdown-it-py and google-chrome).
- OOT reference library: `scripts/oot_library.py` — `check`, `add` (copy unchanged, sha256 recorded,
  never overwrites), `attest` (developer-verified release), `validate`, `promote` (needs reviewer +
  build evidence). Never edit an existing library patch.
- Stage references: `references/00-…09-*.md`; dependencies: `references/dependencies.md`; report
  template: `references/report-template.md`.
