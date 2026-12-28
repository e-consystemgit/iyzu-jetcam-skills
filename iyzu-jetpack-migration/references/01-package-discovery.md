# Stages 3-4: Customer package discovery and source release

## Run
```bash
sha256sum <archive> > <run>/evidence/original-archive.sha256
python3 scripts/pkg_discover.py <package dir | .tar | .tar.gz | .tgz> \
  --extract-to <run>/package --extract-inner --json <run>/reports/package_inventory.json
```
- Extraction goes into a new empty dir; entries escaping it (`../`, absolute paths), links pointing
  outside and device nodes abort the extraction. The original archive is only read.
- No package script is executed. `script_review` lists risky lines (sudo, rm -rf, dd, apt, cp to
  /boot, chown, config-by-hardware, reboot…). Running any of them needs review + the user's OK.
- Do not ask the user for paths that discovery resolved.

## What it identifies
| Item | How |
|---|---|
| product, platforms, L4T/JP label, date, revision | names (labels only) |
| OOT / DTB / module patches | content (paths under `nvidia-oot/`, `hardware/` or `.dts*`, new driver `.c`) and name; name≠content ⇒ ambiguity |
| driver source dirs | `.c` + `Makefile` outside `Application/` |
| `components` | present/absent per kind; absent OOT/DT ⇒ that stage SKIPPED(absent); no module patch and no driver dir ⇒ blocker |
| firmware | `Firmware/`; expected names from `request_firmware` literals and DT name properties; referenced-but-missing ⇒ blocker |
| firmware (not required) | `firmware_compared_only`: `*.bin` literals that appear only as `strcmp`/`strncmp` operands (variant branches, e.g. another sensor's boot data; required only if the migrated DT names them, `fw_tool.py discover` decides) · `firmware_embedded`: `#include "x.bin"` or a file the patch itself adds (compiled into the module, no `/lib/firmware` file). Neither is a blocker |
| ISP files, libraries (ELF arch), apps (sources/binaries), scripts | suffix, ELF header, location |
| integrity | every `*.md5` manifest verified; uncovered files listed |
| source-version evidence | inner archive names, `/lib/modules/<krel>` in scripts, **vermagic of prebuilt .ko** |

## Decide the source release
Order of evidence: prebuilt module vermagic / script kernel paths → OOT patch identity and context
(`oot_patch.py scan-refs --compare`, which scans the bundled `references/oot/` library by default; also
`oot_library.py report --package-patch` records which bundled references are identical) → names. Record conflicts (e.g. a package labelled L4T36.4.3
whose OOT patch equals the historical patch labelled 36.4.4). The source release matters for
evidence only; the migration itself is driven by the target source.

## Source-release binaries
Prebuilt `.ko`/`.dtbo`/`Image` are evidence only — never installed on another kernel. Libraries,
apps and ISP files go through `userspace_abi.py` (stage 10b) before any deployment decision.

## Component register
After the inventory (`isp_tuning_misc` lists `misc/*.isp`): `python3 scripts/components.py init --run <run>`. Every discovered component starts
as `required`; only the user's explicit, per-run instruction makes one `excluded`
(`references/06-firmware.md` §Per-run component register).
