# Stage 7: OOT patch migration (patch-only references, target BSP authoritative)

The bundled library `references/oot/` (catalogue `patch-index.json`, interface `scripts/oot_library.py`,
see `references/oot/README.md`) holds e-con OOT patches only — no NVIDIA source trees, no pre-patch
originals. Versions are established by evidence (`L4T<ver>/`: every pre-image blob equals a BSP whose
release file states `<ver>`, or a recorded developer attestation via `oot_library.py attest`); everything
else is in `unverified/` with its filename label untrusted. Neither placement makes a patch applicable:
only `EXACT-BASELINE` (pre-image blobs equal the target files) does.
A workspace `oot_references/` dir is optional extra evidence (`scan-refs --refs`). The migration needs
only the customer patch, the target source and the bundled library. The target BSP's `source/nvidia-oot` (and `source/Makefile`) is the
only implementation used for migration, patch generation and compilation.

## Steps
```bash
P=<run>/package/<pkg>/Kernel/<...>_oot.patch ; T=<BASE_BSP>/Linux_for_Tegra/source ; S=<run>/Linux_for_Tegra/source
# 0. library integrity, then reference selection + OOT migration report (target L4T/kernel detected from the BSP)
python3 scripts/oot_library.py check
python3 scripts/oot_library.py report --run <run> --bsp <BASE_BSP>/Linux_for_Tegra --package-patch $P
#    -> reports/oot_reference_selection.json, oot_reference_analysis.json, oot_migration_report.{json,md}
# 1. identical/related bundled patches + label conflicts (default refs = bundled library)
python3 scripts/oot_patch.py scan-refs --compare $P --json <run>/reports/oot_refs.json
# 2. per-hunk analysis of the CUSTOMER patch against the ORIGINAL target tree (read-only dry runs)
python3 scripts/oot_patch.py analyze --patch $P --tree $T --json <run>/reports/oot_analysis.json --brief
# 3. pristine baseline of every touched file, copied from the ORIGINAL target
python3 scripts/oot_patch.py snapshot --original $T --out <run>/baseline/oot --from-patch $P
# 4. apply only hunks you decided to apply as-is (fuzz 0) into STAGING
python3 scripts/oot_patch.py apply-hunks --patch $P --tree $S --hunk 2 --hunk 5 ... --log <run>/logs/oot_apply.json
# 5. migrate the rest by hand in $S (edit tool), each with evidence
# 6. regenerate the target patch and prove it applies to a fresh baseline with zero fuzz
python3 scripts/oot_patch.py regen --baseline <run>/baseline/oot --tree $S --out <run>/patches/oot/<product>_L4T<target>_oot.patch
python3 scripts/oot_patch.py verify --patch <that> --baseline <run>/baseline/oot --tree $S --json <run>/reports/oot_patch_verify.json
patch -p1 --dry-run -F0 -d $T < <that>      # also against the full original tree
```

## Hunk statuses and required decision
| Status | Meaning | Decision |
|---|---|---|
| CLEAN | applies with fuzz 0 (offset OK) | apply, after reading the target context once |
| FUZZ_REVIEW | needs fuzz | **manual**: read target code; place by meaning, not by fuzz (a fuzzy hunk was observed landing 69 lines away from its label) |
| REJECT | context gone | **manual**: find the equivalent code in target, port the intent |
| ALREADY_PRESENT | reverse-applies or result text present | drop; cite target file:line |
| LIKELY_PRESENT | rejected, but every added line already exists in target | verify semantics at the target site; usually drop with file:line evidence |
| DUP_HAZARD | forward "succeeds" but added lines already exist | drop; applying would duplicate code |
Also drop hunks that are wrong for the target API (example: an unconditional `return 0;` in a remove
callback the target declares `void`) and say why. The same customer patch gives different statuses on
different targets (observed: capture-ivc hunks ALREADY_PRESENT/DUP_HAZARD on one release, CLEAN on an
older one) — always analyse against the actual target.

Never take a hunk from a historical patch that the customer patch does not contain unless the target
requires it to build/function; if you consider one, record it as "historical evidence, not adopted"
or "adopted because …" with the target evidence.

## Build-system hunks
The top-level `source/Makefile` differs per release (targets, variables, how goals are forwarded).
Read the target Makefile first. Port the customer intent (e.g. a `sensor-driver` target,
`CONFIG_VIDEO_ECAM=y`) using only variables that exist in the target Makefile — every variable a
customer hunk references must be checked (`grep -n '^VAR\b\|VAR :\?=' source/Makefile`); one
observed customer target used a variable the target Makefile no longer defined. Pass the OOT
`Module.symvers` via `KBUILD_EXTRA_SYMBOLS` and the include/conftest roots the target uses so the
sensor driver resolves NVIDIA camera symbols/headers. Put customer `ccflags` after the target's own
`subdir-ccflags-y` block and check whether the target adds `-Werror` (then all e-con OOT code must
compile warning-free).

## Report (per OOT migration)
Customer OOT patch (sha256) · historical patches found + identical matches · label conflicts ·
target OOT source inspected (path, L4T) · per-hunk table (status, decision, evidence) · manually
migrated changes · generated patch (sha256) · fresh re-apply result · build result · assumptions.

## Direction and release families
Older→newer, newer→older and same-family moves use exactly this procedure. Newer→older: hunks that
depend on newer upstream code show as REJECT/FUZZ on the older target; port intent or drop with
reason. Code that later went upstream is CLEAN on older targets and ALREADY_PRESENT on newer ones.

## Reference selection (`oot_library.py select` / `report`)
Evidence, not names: for each bundled patch the pre-image blobs (`index <old>..`) are compared with the
target files and the patch is dry-run (`-F0`). Modes:
| Mode | Meaning | Policy |
|---|---|---|
| `EXACT-BASELINE` | every pre-image blob equals the target file | hunks may be applied after per-hunk review; the customer patch stays the change set |
| `SAME-LABEL-REFERENCE` | label equals the target, pre-image differs | reference only |
| `LATEST-OLDER-REFERENCE` | no exact match (new/unknown release): latest bundled reference not newer than the target | reference only |
| `NEAREST-NEWER-REFERENCE` | target older than every reference | reference only |
| `CONFLICT` | two different patches both match the baseline exactly | developer decides; nothing applied |
`apply-hunks` refuses a bundled patch (also a renamed copy: matched by sha256) unless
`--selection <run>/reports/oot_reference_selection.json` says `EXACT-BASELINE` for that patch.

## OOT migration report (every run)
`reports/oot_migration_report.{json,md}`: detected target L4T + kernel; selected reference + reason;
conflicts; per reference change: `already-present` (in the original target), `migrated-in-run` (in the
staged tree), `decided-in-run` (decision recorded in `reports/oot_reference_decisions.json` with evidence),
`not-in-package-patch` (reference-only change the customer patch lacks; not adopted unless the target
needs it), `needs-migration-clean`, `manual`, `incompatible` (API/file absent in target), `uncertain`;
each with file, function, target location and the lines to add/remove; kernel/OOT API check of
identifiers used by added C lines; run patch + verification results. Three separate results:
**reference selection**, **migration completion** (`COMPLETE-IN-RUN` only when nothing is pending
review), **target build** (`VERIFIED` only with `oot_patch_verify` + `rootfs_install_verify` PASS).
Changes still needing work are written as `<run>/proposed/oot/<ref>_to_L4T<target>.proposed.patch`
(fuzz-0 hunks only; `PROPOSED-UNREVIEWED`; never applied; never written into the library).

## Customer patch first (library optional)
`oot_library.py report --package-patch P` analyses the customer patch directly against the target source in
every run, including with an empty or missing library (`library_check: NO-LIBRARY`, selection
`NO-REFERENCE`). Per customer hunk: `already-present` · `migrated-in-run` · `decided-in-run` (recorded in
`reports/oot_reference_decisions.json` with `"reference": "package-patch"`) · `applies-clean` · `manual`
(fuzz/reject, target location found) · `incompatible` (added code calls an identifier absent from the target;
`api_candidates` lists similar target identifiers with file:line) · `needs-developer` (file gone, or context
gone with no target location and no reference evidence, or an API with no candidate). Outcome and action:

| Outcome | Action |
|---|---|
| `INTEGRATED` | every customer change present in the target/run or decided with evidence |
| `APPLIES-CLEAN` | whole patch applies with fuzz 0 and no API problem: apply in staging, regen + verify, build, continue |
| `PARTIAL` | apply the clean hunks; migrate the failed ones at the listed locations; for API changes read the new implementation and prepare the change for review |
| `DEVELOPER-INTERVENTION-REQUIRED` | ask the developer the `developer_questions`; migrate everything else meanwhile; nothing guessed |

The proposed patch `<run>/proposed/oot/<customer patch>_to_L4T<t>.proposed.patch` holds the clean customer
hunks (not applied). A library reference, when one exists, is reported as secondary evidence (per-hunk
`reference_evidence`, and its own comparison section). Stages: `reference_selection` ·
`package_patch_analysis` · `migration_completion` · `target_build`, each separate.

## New release (no matching bundled reference)
1. Get the new BSP from the user; run stage 1 on it (`bsp_init.py` warns "NEW release").
2. `oot_library.py report --package-patch P` — never stops for lack of a matching patch: the customer
   patch is analysed directly against the target (above); if the library has an older reference it is
   used as extra evidence (`LATEST-OLDER-REFERENCE`), if not the analysis is the same without it.
3. Migrate the customer patch with `analyze` against the new target; inspect every touched function,
   struct, callback, header, Makefile/Kbuild rule and conftest macro in the new tree; use the report's
   manual items, API check and proposed patch as the developer worklist.
4. Port, regenerate, verify, build exactly as above. Mark the release "ported, hardware-untested".
5. Library maintenance (developer, after review): `oot_library.py add --patch <reviewed patch>
   --baseline <new BSP>/Linux_for_Tegra/source --provenance ... --by ...` (copied unchanged; `L4T<ver>/`
   only when the baseline proves it; never overwrites), `validate`, add a regression test, run the suite;
   `promote --reviewed-by --build-evidence` only after a passing target build. Never edit an existing
   library patch and never claim JetPack support because a file was added.
