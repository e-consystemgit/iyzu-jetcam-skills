# Changelog — iyzu-jetpack-migration

This project uses [Semantic Versioning](https://semver.org/): MAJOR for workflow or interface changes
that break existing runs, MINOR for new stages, releases or features, PATCH for fixes and
reference updates. The version lives in `VERSION` and in the `metadata.version` field of both
`SKILL.md` files. Keep all three in step.

## [1.0.0] — 2026-12-22
First customer release.

### Included
- Full package porting (Mode B) and driver-only porting (Mode A) between any JetPack/L4T releases,
  in either direction. The target BSP is the only authority.
- Stages: base BSP init, package discovery, driver porting, OOT migration (package-first, with the
  bundled reference library as optional evidence), DT porting, module patch, firmware/userspace,
  staged build and verification, rootfs install with authorization, backups and rollback, flashing
  handoff to NVIDIA `jetson-flash-image` behind a Force Recovery Mode gate (or a verified artifact ZIP),
  and post-flash hardware validation and debugging guides.
- Bundled OOT reference patches for L4T 36.3.0, 36.4.0, 36.4.3, 36.4.4, 36.5.0 and 39.2.0, indexed by
  SHA-256.
- Driver porting workflow included: `scripts/porting.py`
  (`intake`, `classify`, `diff`, freshness-checked `build`), `references/driver-reference-map.yaml`, and its
  rules in `references/02-driver-porting.md`. One skill to install; JetPack labels outside 6.0-7.2.1 are
  recorded as a note instead of refused, because the target BSP decides.
- Self-test suite: unit tests (`python3 tests/run_tests.py`).

### Validation
- Ported successfully on 3 e-con camera products before release.
- Merged skill re-validated 2026-12-22: e-CAM212_CUONX driver ported L4T36.4.3 -> R39.2.0 (kernel 6.8.12)
  from the skill alone; the driver changes matched the earlier verified port, and the module built fresh with
  matching vermagic, no unresolved symbols and no CRC mismatches. Build only, not tested on hardware.
- Fixes from that test: staging no longer copies `bootloader/system.img{,.raw}` (~14 GB); the run id is
  chosen at the start, so stage 0-4 reports land in the run; `porting.py intake` runs without a source
  BSP; recipe for building the driver as an external module; corrected the R39.2.0 Makefile note.

### Packaging
- Released as **IYZU_JetPack_Migration**, skill directory `iyzu-jetpack-migration`.
- NVIDIA `jetson-flash-image` documented as a prerequisite, with its official source and install steps
  (user guide §1.5 and the missing-skill notice).
- Licensed under Apache-2.0 (`LICENSE.txt`, `NOTICE`); bundled OOT reference patches remain GPL-2.0
  (`THIRD_PARTY_NOTICES.md`). Added `VERSION`, this changelog and SKILL.md `license` / `compatibility` /
  `metadata` (including `display-name`) fields.
