# Bundled OOT patch reference library

e-con Systems OOT (NVIDIA `nvidia-oot` + top-level `source/Makefile`) patches from earlier releases,
shipped inside the skill so a porting run needs no external OOT repository, no internal path and no
customer patch collection. `scripts/oot_library.py` is the only interface; `patch-index.json` is the
authoritative catalogue.

## What these files are — and are not
- **Migration references (patch-only evidence).** They show which OOT changes e-con camera drivers
  needed on earlier releases. They are not NVIDIA source trees and never a baseline.
- **Never applied blindly.** The target BSP's `Linux_for_Tegra/source/nvidia-oot` is always
  authoritative. A customer package's own OOT patch (if present) is the change set that is migrated;
  a library patch only guides that work. A filename/version label never selects a patch by itself.
- **Optional.** A porting run never requires a library match: the customer package patch is always
  analysed directly against the target BSP (`report --package-patch`); references only add evidence.
- **Not a support claim.** A JetPack/L4T release is not "supported" because a patch file exists here.

## Layout
| Path | Meaning |
|---|---|
| `L4T<ver>/` | version **established**, either by evidence — every pre-image git blob of the patch equals the file in a BSP source tree whose `nv_tegra_release` states `<ver>` (`baseline-blob-verified`) — or by a recorded developer statement (`developer-attested`, `attested_by`, previous evidence kept) |
| `unverified/` | version **not established**: the release in the filename is a label only (`label-only`), or the pre-image matched a source tree without a release file (`baseline-blob-match-unverified-tree`) |
| `patch-index.json` | one entry per patch (below) |

Files are copied byte-for-byte from their source; `provenance.original_sha256` equals `sha256`.
Library patches are never edited — corrections are new files.

## `patch-index.json` entry
`id` (filename) · `path` · `sha256` · `normalized_sha256` (ignoring index lines and hunk line numbers:
equal ⇒ same change set) · `label` (filename L4T/JP, untrusted) · `source_l4t` / `source_jetpack`
(null unless established) · `version_evidence {level, detail}` · `kernel_line` (from the matched tree,
else null) · `subsystems` · `modified_files` · `functions` (per file, from hunk headers) ·
`functionality` (derived from the patch text) · `hunks` · `base_blobs` (pre-image blob per file) ·
`ordering` · `provenance` · `support_status` · `validations` · `notes`.

`support_status`: `historical-reference` (imported, not re-validated) → `unvalidated` (newly added) →
`baseline-validated` (pre-image blobs + `patch -F0 --dry-run` pass on a release-identified tree) →
`supported` (only via `promote --reviewed-by --build-evidence`).

`version_evidence.level` (strongest first): `baseline-blob-verified` > `developer-attested` >
`baseline-blob-match-unverified-tree` > `label-only`. Attestation sets the release label only: it never
changes `support_status`, never overrides blob evidence (attesting a different release than a blob-verified
one is refused), and never makes a patch applicable — application still requires `EXACT-BASELINE`, i.e. the
pre-image blobs must equal the target's files.

## Use in a porting run (stage 7)
```bash
python3 scripts/oot_library.py check                                   # checksums + index integrity
python3 scripts/oot_library.py report --run <run> --bsp <target Linux_for_Tegra> \
        [--package-patch <package OOT patch>]                          # -> reports/oot_migration_report.{json,md}
```
Selection modes: `EXACT-BASELINE` (patch made on this exact source; hunks still go through per-hunk
analysis and review), `SAME-LABEL-REFERENCE`, `LATEST-OLDER-REFERENCE` (new release: latest older
reference), `NEAREST-NEWER-REFERENCE`, `CONFLICT` (two different exact matches: developer decides).
Every mode except `EXACT-BASELINE` is **reference-only**: `oot_patch.py apply-hunks` refuses library
patches unless the run's selection is `EXACT-BASELINE` for that same patch.

## Adding a reference for a new release (developer)
1. Migrate and verify the change in a run (stage 7 + build); review the proposed patch
   (`<run>/proposed/oot/*.proposed.patch` and the manual items in the report).
2. `python3 scripts/oot_library.py add --patch <reviewed patch> --baseline <BSP>/Linux_for_Tegra/source
   --provenance "<where it comes from>" --by "<who, date>"` — copied unchanged into `L4T<ver>/` only if
   the baseline proves the version, else `unverified/`; sha256 and metadata recorded; never overwrites.
3. `python3 scripts/oot_library.py validate --id <file> --baseline <same source> --by ...`.
4. Add a regression test (tests/run_tests.py, OOT_LIB_UNIT) and run the suite.
   A patch whose release the developer verified outside the skill (no baseline tree at hand):
   `attest --id <file> --l4t <ver> [--jetpack <jp>] --detail "<what was verified>" --by "<who>"` moves it
   from `unverified/` to `L4T<ver>/` with bytes and sha256 unchanged.
5. Only after review + a passing target build: `promote --id <file> --reviewed-by ... --build-evidence ...`.

## Current contents (2026-12-09)
| File | Version evidence | Notes |
|---|---|---|
| `L4T39.2.0/L4T39.2.0_JP7.2.0_oot.patch` | baseline-blob-verified (R39.2.0 BSP, 8/8 files); baseline-validated | kernel 6.8 |
| `L4T36.3.0/L4T36.3.0_JP6.0_oot.patch` | developer-attested 2026-12-09 (before: pre-image matched an unidentified 5.15.136 tree, 8/8) | same change set as L4T36.4.3_JP6.1.0 |
| `L4T36.4.0/L4T36.4.0_JP6.1_oot.patch` | developer-attested 2026-12-09 (before: label-only) | |
| `L4T36.4.3/L4T36.4.3_JP6.1.0_oot.patch` | developer-attested 2026-12-09 (before: as L4T36.3.0) | filename says JP 6.1.0; NVIDIA release info maps L4T 36.4.3 to JP 6.2 (`source_jetpack` 6.2) |
| `L4T36.4.4/L4T36.4.4_JP6.2.1_oot.patch` | developer-attested 2026-12-09 (before: label-only) | byte-identical to the e-CAM212_CUONX R02 package patch labelled L4T 36.4.3 |
| `L4T36.5.0/L4T36.5.0_JP6.2.2_oot.patch` | developer-attested 2026-12-09 (before: label-only) | JP 6.2.2 pairing from public info is label-only |

All five 36.x entries remain `historical-reference` (not baseline-validated, not supported): no
release-identified 36.x source tree was available to blob-verify them in the skill.

Distribution: these patches contain e-con changes plus context lines of NVIDIA's public OOT sources.
SPDX headers of the patched files in the R39.2.0 public sources: `nvidia-oot/**` GPL-2.0-only / GPL-2.0,
top-level `source/Makefile` BSD-3-Clause (checked 2026-12-09; not legal advice). Approval for customer
distribution is the skill owner's decision; the library contains no NVIDIA source trees, no proprietary
e-con driver sources and no unrelated repository files.
