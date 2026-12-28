# Dependencies

Check with `python3 scripts/deps.py [--chip-family tNNN] [--boot-dev DEV] [--flash-skill NAME] [--skill-dir D]
--json <run>/reports/deps.json` at the start of a task and again before stage 16. Results are never
carried over from an earlier session: skills and tools can appear or disappear between sessions.

## Classes
| Class | Needed for | Dependencies | If missing |
|---|---|---|---|
| Core package migration | stages 1-10 (BSP init, discovery, driver/API scan, OOT, DT analysis, firmware, userspace ABI) | python3, PyYAML, `patch`, `diff`, `tar`, `readelf`; the user's target BSP sources | stop; ask the user to install the tool |
| Optional build stages | 11-13, 15 (modules, DTBOs, verification) | target kernel build output (from the BSP), aarch64 cross toolchain (`bsp_init.py` finds it), `make`, cross `nm`/`objcopy`, `modinfo`, `dtc`/`fdtoverlay` (or the BSP's), `c++filt` | build stages BLOCKED; analysis results stay valid |
| Rootfs integration | 14 | `depmod`, `modprobe`, `qemu-aarch64-static` (chroot of the BSP's initrd tool), `sudo` + a password route (cached credentials, desktop askpass dialog via `scripts/askpass.sh`, or a terminal); the target BSP's own initrd tool | no route ⇒ `NEEDS-USER-SUDO` (one command for the user); tool missing ⇒ stage 14 BLOCKED; plan + artifacts stay ready |
| Image generation + flashing (external) | 16-18 | external flashing skill — default NVIDIA **`jetson-flash-image`**; host `lsusb`; the kit in Force Recovery Mode | only stages 16-18 pause (`BLOCKED-DEPENDENCY`); everything else continues |
| Hardware validation | 19 | flashed kit with `v4l2-ctl`, `media-ctl`, `i2cdetect`, GStreamer + `nvarguscamerasrc` (RAW/ISP) | stage 19 UNTESTED |
| Driver helper (bundled) | 6, 11-13 | `scripts/porting.py` (`intake/classify/diff/build`), `references/driver-reference-map.yaml` | part of the skill; always present |

`jetson-flash-image` is a flashing dependency only. It is never needed for discovery, driver porting,
OOT/DT migration, module builds or rootfs integration, and it is never copied into this skill.

## Flashing skill discovery (`deps.py`, also run inside `flash_plan.py`)
1. Search skill roots: `~/.claude/skills`, `<cwd>/.claude/skills`, `<workspace>/.claude/skills`,
   `--skill-dir`, plugin `skills/` dirs under `~/.claude/plugins`. Match by the SKILL.md `name:`.
2. Read its SKILL.md; resolve every local file it references; record missing ones (e.g. a copy
   installed without the bundle's shared `context/` dir) as warnings — then read those instructions
   from the bundle the user installed, or tell the user what is missing.
3. Match the target: chip family (`flash_plan.py` derives it from the conf `CHIPID`) and boot medium
   must be documented by the skill; it must contain a recovery-mode and explicit-confirmation gate.
4. Status: `AVAILABLE` (complete), `INCOMPLETE` (found, referenced reference/script/context files missing: not
   used; notice + install hint + manual-flash option), `BLOCKED-UNSUPPORTED`, `BLOCKED-DEPENDENCY`.
   Whenever flashing does not happen, the compiled artifact ZIP is delivered (`deliver.py package`).

5. Missing or `INCOMPLETE` ⇒ `install_offer`: a complete local bundle copy (setup.sh + skills/<name>, every
   reference resolved) found under the home directory (depth-limited) or `$ECON_FLASH_BUNDLE_SEARCH`.
   Installed only with the user's permission via `scripts/flash_skill_install.py` (bundle's own
   `setup.sh --workspace`; no overwrite; revalidated). See `08-flash-integration.md` §0.

## When it is missing
Show exactly:
> Required dependency not found: NVIDIA jetson-flash-image.
>
> The camera package migration and rootfs integration can continue, but image generation/flashing
> requires an appropriate Jetson flashing skill.
>
> Please install or make the NVIDIA jetson-flash-image skill available to Claude Code, then ask me to continue.
>
> Official source: https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills
> Install the complete bundle: `git clone https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills.git && cd jetson-bsp-skills &&
> ./setup.sh --workspace <workspace>`

Add `install_hint` from `deps.py`: it reports only sources evidenced on this host (a local clone's
`git remote` and its `setup.sh`). Example found on the development host: a clone whose origin is
`https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills.git`, installed per its README with
`./setup.sh --workspace <workspace>` (populates `<workspace>/.claude/skills` and `.claude/context`).
No local copy ⇒ give the user the official source above; never download it automatically and never use
another URL or install method. Do not write a replacement
flashing procedure. Keep the run; when the user says the skill is installed, rerun `deps.py` /
`flash_plan.py` and continue at stage 16 without repeating finished stages.

## Alternative flashing skills
Only when the user explicitly names one: `deps.py --flash-skill <name> [--skill-dir <dir>]`, then
read its SKILL.md fully. Use it only if it supports the detected chip family, storage and L4T
release and has its own recovery/confirmation gate; the Force Recovery gate in
`08-flash-integration.md` applies regardless. Never substitute an unverified procedure.
