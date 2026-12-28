# <Product> port: L4T <src> (JP <src>) → L4T <tgt> (JP <tgt>)

Run: `<workspace>/staging/<run-id>` · Date · Operator · Mode A/B · Direction (older→newer / newer→older / same family / new release)

## Status summary
| Stage | Status (PASS/FAIL/BLOCKED/UNTESTED/SKIPPED) | Evidence |
|---|---|---|

## 1. Base BSP initialization
(bsp_init.md block; warnings)

## 2. Source package identification
Product, platforms, archive sha256, integrity results, source L4T evidence (names, vermagic, script
paths, OOT patch identity), ambiguities and how resolved, script review summary.

## 3. OOT patch migration
From `reports/oot_migration_report.md` (`oot_library.py report`): target L4T + kernel; **customer patch
against the target first** (outcome INTEGRATED / APPLIES-CLEAN / PARTIAL / DEVELOPER-INTERVENTION-REQUIRED,
per-hunk categories, API candidates, developer questions); then the bundled reference (if any)
selected, mode + reason, conflicts, changes already present / migrated / decided / not in the package patch /
manual / incompatible / uncertain, API check, proposed patch (unreviewed), and separately: reference
selection, package-patch analysis, migration completion, target build.
Customer patch sha256 · historical patches / identical matches / label conflicts · per-hunk table
(id, file, status, decision, evidence: customer / historical / target file:line / reason) · generated
patch + sha256 · fresh re-apply · build.

## 4. Driver changes
Each change: customer site, target evidence, reason. Classification and pixel source.

## 5. Module patch changes
## 6. Device-tree changes
dt_analysis summary, decisions vs NVIDIA reference, regenerated patch, DTBO build warnings,
fdtoverlay check per base DTB.

## 7. Firmware integration
Evidence chain, checksum, destination.

## 7b. Userspace components (ISP files, libraries, applications)
userspace_abi table (status, missing libs/symbols, replacement check), decision per component,
vendor dependency report path.

## 8. Build results
Commands, logs, artifacts with sha256, vermagic, arch, unresolved symbols, CRC checks, signing,
protected-tree check.

## 9. Rootfs integration and deployment manifest
Target found from the working dir (cwd, `Linux_for_Tegra`, rootfs, kernel release), authorization
(when, for which rootfs), privilege route used, per-file table from `rootfs_install_manifest.json`
(source + sha256 → destination, installed sha256, owner/mode, new / replaced + backup + evidence),
preserved stock modules, depmod command, initrd procedure + timestamps, the `rootfs_install_verify.md`
PASS/FAIL/BLOCKED table, excluded components, rollback command. Regenerated patches (sha256).

## 9b. Flashing skill, decision and delivery
- Flashing skill check (this session): status AVAILABLE / INCOMPLETE / BLOCKED-*, path, missing referenced files,
  image-only support, install hint.
- User decision: path A / B / C, the user's words + date (`flash_decision.json`).
- Image generation: done via skill / skipped (why). Physical flashing: done (skill's own result + log) / skipped (why).
- A only: flash_plan status, board facts (user-confirmed), profile, Force Recovery gate state.
- Artifact ZIP (whenever flashing is skipped): path, sha256, file count, `verify-zip` result, excluded components
  left out.
## 10. Package components (from `components.py status`)
Four lists, never merged: required + included · explicitly excluded (reason, who, when; this run only) ·
missing required · pending (compatibility / install). Excluded ≠ missing.
## 11. Remaining blockers / user decisions
## 12. Hardware validation (UNTESTED until run on a kit)
## 13. Assumptions and limitations

## Skill updates from this run
| File | What was added (symptom / check / fix) | Evidence |
|---|---|---|
| `references/...` | ... | ... |
(None: "no new error types this run".)
