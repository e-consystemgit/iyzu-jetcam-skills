#!/usr/bin/env python3
"""Bundled OOT patch reference library (references/oot/) — selection, migration report, maintenance.

The library ships INSIDE the skill: no external OOT repository, no personal or internal paths. Historical
patches are migration REFERENCES (patch-only evidence). The target BSP source is always authoritative and the
customer package's own OOT patch (when present) is the change set that gets migrated.

  check       every indexed patch present, sha256 == index, no unindexed patch files, index fields complete
  select      detect the target (L4T + kernel from the BSP) and pick the reference by EVIDENCE:
                EXACT-BASELINE        every pre-image git blob of the patch == the target file (the patch was made
                                      on this exact source) -> per-hunk analysis may apply hunks after review
                SAME-LABEL-REFERENCE  version label equals the target but the pre-image differs -> reference only
                LATEST-OLDER-REFERENCE / NEAREST-NEWER-REFERENCE (no exact match: new or unknown release)
                                      -> reference only, never applied
                CONFLICT              two different patches both match the target baseline -> developer decides
              A filename/label never selects a patch on its own.
  report      per-run OOT migration report: target, selected reference + reason, per-change status against the
              target (already present / migrated in the run / clean-needs-migration / manual / incompatible /
              uncertain), kernel-API check, proposed patch for developer review (never applied), run patch and
              build verification evidence. Writes <run>/reports/oot_migration_report.{json,md}.
  add         maintainer: add a new patch file to the library (copied unchanged, never overwrites), index it with
              sha256, files, functions, functionality, base blobs; support_status "unvalidated".
  validate    maintainer: check an indexed patch against a baseline source tree (pre-image blobs + patch -F0
              dry-run); records the result; "baseline-validated" only if both pass.
  promote     maintainer: mark a baseline-validated reference "supported" — needs --reviewed-by and
              --build-evidence. Adding or validating a file never claims JetPack support.

Library location: <skill>/references/oot (override only for tests: $ECON_OOT_LIBRARY).
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import SKILL_DIR, l4t_from_release_file, load_reference_map, normalized_patch, parse_patch, sha256, write_json  # noqa: E402

LABEL_RE = re.compile(r'L4T(?P<l4t>\d+\.\d+(?:\.\d+)?)[_-]JP(?P<jp>\d+(?:\.\d+)*)', re.I)
EVIDENCE_RANK = {'baseline-blob-verified': 4, 'developer-attested': 3, 'baseline-blob-match-unverified-tree': 2,
                 'label-only': 1, 'unknown': 0}
SUPPORT = ('unvalidated', 'historical-reference', 'baseline-validated', 'supported')
REQUIRED = ('id', 'path', 'sha256', 'normalized_sha256', 'label', 'source_l4t', 'version_evidence', 'kernel_line',
            'subsystems', 'modified_files', 'functions', 'functionality', 'base_blobs', 'ordering', 'provenance',
            'support_status')
C_KEYWORDS = set('if else for while do switch case return sizeof struct union enum static const volatile unsigned '
                 'signed int char long short void goto break continue default typedef extern inline defined'.split())


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def library_dir():
    return Path(os.environ.get('ECON_OOT_LIBRARY') or SKILL_DIR / 'references' / 'oot').resolve()


def load_index(lib=None):
    lib = lib or library_dir()
    f = lib / 'patch-index.json'
    if not f.is_file():
        return {'schema': 1, 'library': 'references/oot', 'patches': []}
    return json.loads(f.read_text())


def save_index(idx, lib=None):
    lib = lib or library_dir()
    idx['updated'] = now()
    idx['patches'].sort(key=lambda e: (vkey(e.get('source_l4t') or e['label'].get('l4t')), e['id']))
    write_json(lib / 'patch-index.json', idx)


def vkey(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except (TypeError, ValueError):
        return ()


def git_blob(path):
    d = Path(path).read_bytes()
    return hashlib.sha1(b'blob %d\0' % len(d) + d).hexdigest()


def base_blobs(text):
    """{path: abbreviated pre-image blob} from the 'index <old>..<new>' lines of a git-style patch."""
    out = {}
    for m in re.finditer(r'^diff --git a/(\S+) b/\S+\n((?:(?!diff --git).*\n)*?)index ([0-9a-f]+)\.\.', text, re.M):
        out[m[1]] = m[3]
    return out


def blob_match(blobs, tree):
    tree = Path(tree)
    hits = {p: (tree / p).is_file() and git_blob(tree / p).startswith(b) and not set(b) <= {'0'}
            for p, b in blobs.items()}
    return hits, (sum(hits.values()) / len(hits)) if hits else 0.0


def dry_run(patch_file, tree):
    p = subprocess.run(['patch', '-p1', '-d', str(tree), '--dry-run', '-F0', '-N', '-f', '--no-backup-if-mismatch',
                        '-i', str(patch_file)], capture_output=True, text=True)
    return p.returncode == 0, (p.stdout + p.stderr)[-1500:]


def tree_release(tree):
    """L4T release of a source tree from the nearest Linux_for_Tegra nv_tegra_release (None = unverified)."""
    for c in [Path(tree).resolve()] + list(Path(tree).resolve().parents):
        for f in (c / 'rootfs/etc/nv_tegra_release', c / 'nv_tegra_release'):
            r = l4t_from_release_file(f)
            if r:
                return r
    return None


def kernel_version(tree):
    for mk in sorted(Path(tree).glob('kernel/*/Makefile')) + [Path(tree) / 'kernel/Makefile']:
        if mk.is_file():
            t = mk.read_text(errors='replace')[:2000]
            v = [re.search(rf'^{k}\s*=\s*(\d+)', t, re.M) for k in ('VERSION', 'PATCHLEVEL', 'SUBLEVEL')]
            if all(v):
                return '.'.join(x[1] for x in v)
    return None


# ------------------------------------------------------------------------------------------- describe
def describe(files):
    """Content-derived description (rules on the patch text only; no outside knowledge)."""
    funcs, func_txt, subsys = {}, [], set()
    for f in files:
        names = []
        for h in f.hunks:
            m = re.search(r'@@[^@]*@@\s*(.*)', h.header)
            ctx = (m[1].strip() if m else '')
            fn = re.search(r'([A-Za-z_]\w*)\s*\(', ctx)
            names.append(fn[1] if fn else (ctx[:60] or '(file start)'))
        funcs[f.path] = sorted(set(names))
        add = '\n'.join(l for h in f.hunks for l in h.added)
        p = f.path
        if p == 'Makefile' or p.endswith('/Makefile') and 'nvidia-oot/Makefile' != p:
            subsys.add('build-system')
            if 'sensor-driver' in add:
                func_txt.append('Makefile: adds a sensor-driver build target that builds the e-con sensor drivers'
                                + (' (optional PWM_MCU helper)' if 'PWM_MCU' in add else ''))
        elif p == 'nvidia-oot/Makefile':
            subsys.add('build-system')
            if 'CONFIG_VIDEO_ECAM' in add:
                func_txt.append('nvidia-oot/Makefile: defines CONFIG_VIDEO_ECAM for the OOT build')
        elif '/rtcpu/capture-ivc' in p:
            subsys.add('rtcpu/capture-ivc')
            if 'sem' in add:
                func_txt.append(f'{Path(p).name}: per-channel semaphore with timeout when acquiring capture-ivc channel ids')
        elif '/camera/vi/' in p:
            subsys.add('camera/vi')
            bits = []
            if 'econ_' in add:
                bits.append('e-con stream monitor / frame-error tracking')
            if 's_parm' in add:
                bits.append('VIDIOC_S_PARM/G_PARM (multiple frame rates)')
            if 'timestamp' in add:
                bits.append('buffer timestamp for synchronization')
            if 'bytesperline' in add:
                bits.append('bytesperline alignment under CONFIG_VIDEO_ECAM')
            if p.endswith('vi5_formats.h'):
                bits.append('format table entries guarded by CONFIG_VIDEO_ECAM')
            func_txt.append(f"{Path(p).name}: " + (', '.join(bits) or f'changes in {", ".join(funcs[p])}'))
        elif p.endswith('tegracam_ctrls.c'):
            subsys.add('camera/tegracam')
            func_txt.append('tegracam_ctrls.c: control handling in ' + ', '.join(funcs[p])
                            + (' guarded by CONFIG_VIDEO_ECAM' if 'CONFIG_VIDEO_ECAM' in add else ''))
        elif p.endswith('sensor_common.c'):
            subsys.add('camera/sensor_common')
            func_txt.append('sensor_common.c: i2c device config'
                            + (' honours i2c-mux deselect-on-exit (CONFIG_VIDEO_ECAM)' if 'i2c-mux' in add else ''))
        elif '/media/i2c/' in p:
            subsys.add('media/i2c')
            func_txt.append(f"{Path(p).name}: changes in {', '.join(funcs[p])}")
        else:
            subsys.add(str(Path(p).parent))
            func_txt.append(f"{Path(p).name}: changes in {', '.join(funcs[p])}")
    return funcs, sorted(subsys), func_txt


def make_entry(path, lib, label=None):
    text = path.read_text(errors='replace')
    files = parse_patch(text)
    funcs, subsys, func_txt = describe(files)
    m = LABEL_RE.search(path.name) or LABEL_RE.search(path.parent.name)
    return {'id': path.name, 'path': str(path.relative_to(lib)), 'sha256': sha256(path), 'size': path.stat().st_size,
            'normalized_sha256': hashlib.sha256(normalized_patch(text).encode()).hexdigest(),
            'label': label or (m.groupdict() if m else {}), 'hunks': sum(len(f.hunks) for f in files),
            'modified_files': [f.path for f in files], 'subsystems': subsys, 'functions': funcs,
            'functionality': func_txt, 'base_blobs': base_blobs(text),
            'ordering': 'standalone: apply with -p1 inside Linux_for_Tegra/source; no dependency on another bundled patch known'}


def evidence_for(entry, baseline):
    """Version evidence from a baseline tree: blob match + the tree's own release file."""
    if not baseline:
        return {'level': 'label-only', 'detail': 'version from the filename label only (not verified)'}, None, None
    hits, frac = blob_match(entry['base_blobs'], baseline)
    rel, kv = tree_release(baseline), kernel_version(baseline)
    detail = f'pre-image blobs match {sum(hits.values())}/{len(hits)} files of the baseline tree'
    if frac == 1.0 and rel:
        return {'level': 'baseline-blob-verified', 'detail': detail + f' (tree release L4T {rel})'}, rel, kv
    if frac == 1.0:
        return {'level': 'baseline-blob-match-unverified-tree',
                'detail': detail + ' (tree has no release file: its version is unverified)'}, None, kv
    return {'level': 'label-only', 'detail': detail + ' -> not established; filename label only'}, None, None


# ------------------------------------------------------------------------------------------- check
def check(lib=None):
    lib = lib or library_dir()
    idx = load_index(lib)
    problems, rows = [], []
    seen = set()
    for e in idx['patches']:
        f = lib / e['path']
        miss = [k for k in REQUIRED if k not in e]
        ok = f.is_file() and sha256(f) == e['sha256']
        if not f.is_file():
            problems.append(f"{e['id']}: file missing ({e['path']})")
        elif not ok:
            problems.append(f"{e['id']}: sha256 mismatch (index {e['sha256'][:12]}, file {sha256(f)[:12]}): "
                            'library patches must never be modified; add a new file instead')
        if miss:
            problems.append(f"{e['id']}: index fields missing {miss}")
        if e.get('support_status') not in SUPPORT:
            problems.append(f"{e['id']}: support_status {e.get('support_status')} invalid")
        if e.get('support_status') == 'supported' and not (e.get('promotion') or {}).get('reviewed_by'):
            problems.append(f"{e['id']}: 'supported' without a recorded review")
        seen.add(e['path'])
        rows.append({'id': e['id'], 'sha256_ok': ok})
    for p in sorted(lib.rglob('*')):
        if p.suffix in ('.patch', '.diff') and str(p.relative_to(lib)) not in seen:
            problems.append(f'{p.relative_to(lib)}: patch file not in patch-index.json (use oot_library.py add)')
    return {'library': str(lib), 'patches': rows, 'problems': problems, 'status': 'PASS' if not problems else 'FAIL'}


# ------------------------------------------------------------------------------------------- select
def detect_target(bsp=None, tree=None):
    if bsp:
        from bsp_locate import inspect
        b = inspect(Path(bsp).resolve())
        return {'l4t': str(Path(bsp).resolve()), 'source': str(Path(bsp).resolve() / 'source'),
                'l4t_release': b.get('l4t_release'), 'kernel_release': b.get('kernel_release'),
                'kernel_source_version': kernel_version(Path(bsp).resolve() / 'source')}
    tree = Path(tree).resolve()
    return {'l4t': None, 'source': str(tree), 'l4t_release': tree_release(tree), 'kernel_release': None,
            'kernel_source_version': kernel_version(tree)}


def select(target, lib=None):
    lib = lib or library_dir()
    idx = load_index(lib)
    src = Path(target['source'])
    tl = target.get('l4t_release')
    rows, problems = [], []
    for e in idx['patches']:
        f = lib / e['path']
        if not f.is_file() or sha256(f) != e['sha256']:
            problems.append(f"{e['id']}: failed checksum verification; not used")
            continue
        hits, frac = blob_match(e['base_blobs'], src)
        clean, _ = dry_run(f, src)
        ver = e.get('source_l4t') or e['label'].get('l4t')
        rows.append({'id': e['id'], 'path': e['path'], 'version': ver, 'version_is_established': bool(e.get('source_l4t')),
                     'version_evidence': e['version_evidence']['level'], 'kernel_line': e.get('kernel_line'),
                     'baseline_match': round(frac, 3), 'baseline_hits': hits, 'applies_fuzz0_to_target': clean,
                     'normalized_sha256': e['normalized_sha256'], 'support_status': e['support_status'],
                     'relation': ('unknown' if not (ver and tl) else 'same' if vkey(ver) == vkey(tl)
                                  else 'older' if vkey(ver) < vkey(tl) else 'newer')})
    out = {'time': now(), 'target': target, 'library': str(lib), 'candidates': rows, 'problems': problems,
           'conflicts': [], 'rule': 'selection by evidence (pre-image blobs vs the target source); labels never select'}
    groups = {}
    for r in rows:
        groups.setdefault(r['normalized_sha256'], []).append(r['id'])
    for g in groups.values():
        if len(g) > 1:
            out['conflicts'].append(f'identical content under different names/labels: {sorted(g)}')
    lab = {}
    for r in rows:
        if r['version']:
            lab.setdefault(r['version'], set()).add(r['normalized_sha256'])
    for v, s in lab.items():
        if len(s) > 1:
            out['conflicts'].append(f'different contents labelled L4T {v}')
    rank = lambda r: (EVIDENCE_RANK.get(r['version_evidence'], 0), r['baseline_match'], vkey(r['version']))
    exact = [r for r in rows if r['baseline_match'] == 1.0]
    if len({r['normalized_sha256'] for r in exact}) > 1:
        out.update(mode='CONFLICT', selected=None, apply_policy='DEVELOPER-DECISION: nothing applied',
                   reason=f"several different patches match the target baseline exactly: {sorted(r['id'] for r in exact)}")
        return out
    if exact:
        s = max(exact, key=rank)
        out.update(mode='EXACT-BASELINE', selected=s['id'],
                   apply_policy='per-hunk analysis against the target decides; hunks are applied only after review '
                                '(the customer package patch, if any, remains the change set)',
                   reason=f"all {len(s['baseline_hits'])} pre-image blobs equal the target files"
                          + (f" (version L4T {s['version']}, {s['version_evidence']})" if s['version'] else ''))
        return out
    same = [r for r in rows if r['relation'] == 'same']
    for r in same:
        out['conflicts'].append(f"{r['id']}: labelled L4T {r['version']} like the target but its pre-image differs "
                                f"({r['baseline_match']:.0%} of files): not an exact reference")
    older = [r for r in rows if r['relation'] in ('older', 'same')]
    newer = [r for r in rows if r['relation'] == 'newer']
    pool, mode = (older, 'LATEST-OLDER-REFERENCE') if older else (newer, 'NEAREST-NEWER-REFERENCE') if newer \
        else (rows, 'BEST-EVIDENCE-REFERENCE')
    if not pool:
        out.update(mode='NO-REFERENCE', selected=None, apply_policy='customer patch + target source only',
                   reason='library empty or no usable patch')
        return out
    if mode == 'NEAREST-NEWER-REFERENCE':
        best_v = min(vkey(r['version']) for r in pool)
    else:
        best_v = max(vkey(r['version']) for r in pool) if any(r['version'] for r in pool) else ()
    cand = [r for r in pool if vkey(r['version']) == best_v] or pool
    s = max(cand, key=lambda r: (r['baseline_match'], EVIDENCE_RANK.get(r['version_evidence'], 0)))
    if s['relation'] == 'same':
        mode = 'SAME-LABEL-REFERENCE'
    why = {'LATEST-OLDER-REFERENCE': f"no bundled patch matches the target baseline; latest available reference not newer "
                                     f"than target L4T {tl}",
           'SAME-LABEL-REFERENCE': f'label equals target L4T {tl} but the pre-image differs',
           'NEAREST-NEWER-REFERENCE': f'target L4T {tl} is older than every bundled reference; nearest newer one',
           'BEST-EVIDENCE-REFERENCE': 'target release unknown; best evidence'}[mode]
    out.update(mode=mode, selected=s['id'], reason=f"{why}: {s['id']} (L4T {s['version']}, {s['version_evidence']}, "
                                                    f"baseline match {s['baseline_match']:.0%})",
               apply_policy='REFERENCE-ONLY: never applied to this target; compare + migration report + proposal')
    return out


# ------------------------------------------------------------------------------------------- report
def run_analyze(patch, tree, lib, out):
    refs = str(lib) if lib else tempfile.mkdtemp(prefix='no-oot-library-')    # no library: no reference evidence
    p = subprocess.run([sys.executable, str(HERE / 'oot_patch.py'), 'analyze', '--patch', str(patch), '--tree', str(tree),
                        '--refs', refs, '--json', str(out)], capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f'oot_patch.py analyze failed: {p.stderr[-500:]}')
    return json.loads(Path(out).read_text())


def identifiers(lines):
    ids = set()
    for l in lines:
        l = re.sub(r'"(?:\\.|[^"\\])*"', '', re.sub(r'/\*.*?\*/|//.*', '', l))
        ids |= set(re.findall(r'\b([A-Za-z_]\w{2,})\s*\(', l))
    return {i for i in ids if i not in C_KEYWORDS and not i.isupper()}


def defined_in_patch(files):
    d = set()
    for f in files:
        for h in f.hunks:
            for l in h.added:
                m = re.match(r'\s*(?:static\s+)?(?:const\s+)?[\w\s\*]+?\b([A-Za-z_]\w*)\s*\([^;]*$', l)
                if m:
                    d.add(m[1])
                m = re.match(r'\s*(?:static\s+|inline\s+|const\s+)*[A-Za-z_][\w\s\*]*?\b([A-Za-z_]\w*)\s*\([^;{)]*\)\s*\{', l)
                if m:                                       # one-line definition: `int f(void) { ... }`
                    d.add(m[1])
                m = re.match(r'\s*#define\s+(\w+)', l)
                if m:
                    d.add(m[1])
    return d


def api_check(files, src):
    """Identifiers called by added lines that exist nowhere in the target OOT + kernel headers."""
    want = set()
    for f in files:
        if not f.path.endswith(('.c', '.h')):
            continue                                   # Makefile/Kbuild syntax is not a C API
        for h in f.hunks:
            want |= identifiers(h.added)
    want -= defined_in_patch(files)
    if not want:
        return {}
    roots = [Path(src) / 'nvidia-oot'] + sorted(Path(src).glob('kernel/*/include')) + \
        sorted(Path(src).glob('kernel/*/arch/arm64/include'))
    pat = re.compile(r'\b(' + '|'.join(sorted(map(re.escape, want))) + r')\b')
    found = set()
    for r in roots:
        for p in r.rglob('*'):
            if p.suffix in ('.c', '.h') and p.is_file():
                try:
                    found |= set(pat.findall(p.read_text(errors='replace')))
                except OSError:
                    pass
            if found == want:
                break
    return {i: i in found for i in sorted(want)}


def hunk_in_tree(h, path):
    from oot_patch import contains_block, significant
    if not Path(path).is_file():
        return False
    lines = Path(path).read_text(errors='replace').splitlines()
    tset = {re.sub(r'\s+', '', l) for l in lines}
    add = significant(h.added)
    if not add:                       # e.g. a hunk that only adds '#endif': compare the resulting text block
        return bool(h.added) and contains_block(lines, h.new_text)
    rem = [x for x in significant(h.removed) if x not in set(significant(h.added))]
    return bool(add) and all(x in tset for x in add) and not any(x in tset for x in rem if len(x) > 12)


def package_counterpart(f, h, pkg_files):
    """Does the customer package patch contain a corresponding change (same file, >=50% of significant lines)?"""
    from oot_patch import significant
    mine = set(significant(h.added)) | set(significant(h.removed))
    ctx = (re.search(r'@@[^@]*@@\s*(.*)', h.header) or [None, ''])[1].strip()
    for pf in pkg_files:
        if pf.path != f.path:
            continue
        for ph in pf.hunks:
            other = set(significant(ph.added)) | set(significant(ph.removed))
            if mine and other and len(mine & other) / len(mine) >= 0.5:
                return True
            if not mine and ctx and ctx == (re.search(r'@@[^@]*@@\s*(.*)', ph.header) or [None, ''])[1].strip():
                return True
    return False


def api_candidates(name, src, rel_file):
    """Target identifiers that look like a renamed/replaced `name` (same directory + nvidia-oot/include)."""
    import difflib
    src = Path(src)
    roots = []
    d = (src / rel_file).parent
    if d.is_dir():
        roots += [p for p in d.iterdir() if p.suffix in ('.c', '.h') and p.is_file()]
    inc = src / 'nvidia-oot' / 'include'
    if inc.is_dir():
        roots += [p for p in inc.rglob('*.h') if p.is_file()]
    where = {}
    for p in roots[:4000]:
        try:
            for n, line in enumerate(p.read_text(errors='replace').splitlines(), 1):
                for i in re.findall(r'\b([A-Za-z_]\w{2,})\s*\(', line):
                    where.setdefault(i, f'{p.relative_to(src)}:{n}')
        except OSError:
            pass
    names = [i for i in where if i not in C_KEYWORDS]
    return [{'identifier': c, 'first_seen': where[c]} for c in difflib.get_close_matches(name, names, n=3, cutoff=0.7)]


def target_location(src, f, h):
    tf = Path(src) / f.path
    ctx = [l[1:].strip() for l in h.lines if l.startswith(' ') and len(l.strip()) > 8]
    if not (tf.is_file() and ctx):
        return None
    tl = [l.strip() for l in tf.read_text(errors='replace').splitlines()]
    for c in ctx:                                        # first context line that still exists in the target
        if c in tl:
            return f'{f.path}:{tl.index(c) + 1}'
    return None


PKG_FAILED = ('applies-clean', 'manual', 'incompatible', 'needs-developer')


def package_analysis(pp, src, staged, lib, outdir, decisions):
    """Customer package OOT patch analysed directly against the target source; the library is optional evidence."""
    an = run_analyze(pp, src, lib if Path(lib).is_dir() else None, outdir / 'oot_package_analysis.json')
    files = parse_patch(Path(pp).read_text(errors='replace'))
    api = api_check(files, src)
    hunks, hid = {}, 0
    for f in files:
        for h in f.hunks:
            hid += 1
            hunks[hid] = (f, h)
    rows = []
    for fe in an['files']:
        fobj = next((f for f in files if f.path == fe['path']), None)
        if fe.get('status') in ('MISSING_FILE', 'NEW_FILE', 'FILE_EXISTS'):
            same = fe.get('identical_to_existing')
            in_run = bool(staged) and (Path(staged) / fe['path']).is_file() and fe['status'] == 'MISSING_FILE' and \
                all(hunk_in_tree(h, Path(staged) / fe['path']) for h in (fobj.hunks if fobj else []))
            cat = ('already-present' if same else 'applies-clean' if fe['status'] == 'NEW_FILE'
                   else 'migrated-in-run' if in_run else 'needs-developer')
            rows.append({'file': fe['path'], 'hunk': None, 'analysis': fe['status'], 'category': cat,
                         'question': None if cat != 'needs-developer' else (
                             f"{fe['path']} does not exist in the target OOT: was it moved/renamed/removed upstream, "
                             'and where should this change go?' if fe['status'] == 'MISSING_FILE' else
                             f"{fe['path']} already exists in the target with different content: merge or replace?")})
            continue
        for x in fe['hunks']:
            f, h = hunks[x['id']]
            st = x['status']
            miss = sorted(i for i in identifiers(h.added) if api.get(i) is False) if f.path.endswith(('.c', '.h')) else []
            d = decisions.get(x['id'])
            loc = target_location(src, f, h)
            refs = [e['ref'] for e in x.get('historical_evidence', [])]
            if st in ('ALREADY_PRESENT', 'DUP_HAZARD'):
                cat = 'already-present'
            elif staged and hunk_in_tree(h, Path(staged) / f.path):
                cat = 'migrated-in-run'
            elif d:
                cat = 'decided-in-run'
            elif miss:
                cat = 'incompatible'
            elif st == 'CLEAN':
                cat = 'applies-clean'
            elif st in ('FUZZ_REVIEW', 'LIKELY_PRESENT') or (st == 'REJECT' and (loc or refs)):
                cat = 'manual'
            else:
                cat = 'needs-developer'
            row = {'file': f.path, 'hunk': x['id'], 'function': (re.search(r'@@[^@]*@@\s*(.*)', h.header) or [None, ''])[1][:80],
                   'analysis': st, 'category': cat, 'target_location': loc, 'reference_evidence': refs,
                   'add': [l for l in h.added if l.strip()][:12], 'remove': [l for l in h.removed if l.strip()][:12],
                   'api_not_found': miss}
            if miss:
                row['api_candidates'] = {m: api_candidates(m, src, f.path) for m in miss}
            if d:
                row['decision'] = d
            if cat == 'needs-developer':
                row['question'] = (f"hunk {x['id']} ({f.path} {row['function']}): its context no longer exists in the target "
                                   'and no bundled reference covers it; where/how should this change be made?')
            elif cat == 'incompatible' and not any(row['api_candidates'].values()):
                row['question'] = (f"hunk {x['id']}: {miss} not found in the target and no similarly named replacement; "
                                   'what is the target API for this?')
            rows.append(row)
    cats = ('already-present', 'migrated-in-run', 'decided-in-run') + PKG_FAILED
    summ = {c: sum(1 for r in rows if r['category'] == c) for c in cats}
    open_ = [r for r in rows if r['category'] in PKG_FAILED]
    if not open_:
        outcome, action = 'INTEGRATED', 'every customer change is present in the target or the run (or decided with evidence)'
    elif an.get('whole_patch_fuzz0_applies') and not any(r['category'] in ('incompatible', 'needs-developer') for r in rows):
        outcome, action = 'APPLIES-CLEAN', ('the customer patch applies to the target with fuzz 0: apply it in staging '
                                            '(oot_patch.py apply-hunks), regen + verify, build, then continue')
    elif any(r.get('question') for r in rows):
        outcome, action = 'DEVELOPER-INTERVENTION-REQUIRED', ('not enough information to migrate some changes safely: '
                                                              'ask the developer the questions listed; migrate the rest')
    else:
        outcome, action = 'PARTIAL', ('migrate the failed hunks at the listed target locations (API changes: read the '
                                      'new implementation, see api_candidates), apply the clean ones, regen + verify, build')
    return {'path': str(pp), 'sha256': sha256(Path(pp)), 'whole_patch_fuzz0_applies': an.get('whole_patch_fuzz0_applies'),
            'outcome': outcome, 'next_action': action, 'summary': summ, 'changes': rows,
            'developer_questions': [r['question'] for r in rows if r.get('question')],
            'kernel_api_check': {'identifiers_checked': len(api), 'not_found_in_target': [k for k, v in api.items() if not v]}}



def report(a):
    run = a.run.resolve() if a.run else None
    lib = library_dir()
    target = detect_target(a.bsp, a.tree)
    if a.target_l4t:
        target['l4t_release'] = a.target_l4t
    sel = select(target, lib)
    outdir = (run / 'reports') if run else Path(a.out_dir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    write_json(outdir / 'oot_reference_selection.json', sel)
    rep = {'time': now(), 'target': target, 'selection': {k: sel.get(k) for k in ('mode', 'selected', 'reason',
                                                                                   'apply_policy', 'conflicts', 'problems')},
           'library_check': check(lib)['status'] if lib.is_dir() else 'NO-LIBRARY', 'changes': [], 'proposal': None,
           'basis': 'customer package patch analysed directly against the target; library references are optional evidence'}
    staged = (run / 'Linux_for_Tegra' / 'source') if run and (run / 'Linux_for_Tegra' / 'source').is_dir() else None
    if a.package_patch:
        pp = Path(a.package_patch)
        nh = hashlib.sha256(normalized_patch(pp.read_text(errors='replace')).encode()).hexdigest()
        dfile0 = (run / 'reports' / 'oot_reference_decisions.json') if run else None
        pdec = {d['hunk']: d for d in (json.loads(dfile0.read_text()).get('decisions', [])
                                       if dfile0 and dfile0.is_file() else []) if d.get('reference') == 'package-patch'}
        rep['package_patch'] = package_analysis(pp, target['source'], staged, lib, outdir, pdec)
        rep['package_patch']['identical_to_library'] = [e['id'] for e in load_index(lib)['patches']
                                                        if e['normalized_sha256'] == nh]
        pr = rep['package_patch']
        clean = [r for r in pr['changes'] if r['category'] == 'applies-clean' and r['hunk']]
        if run and pr['outcome'] != 'INTEGRATED':
            pfiles = parse_patch(pp.read_text(errors='replace'))
            ph, i = {}, 0
            for f in pfiles:
                for h in f.hunks:
                    i += 1
                    ph[i] = (f, h)
            pd = run / 'proposed' / 'oot'
            pd.mkdir(parents=True, exist_ok=True)
            name = f"{pp.stem}_to_L4T{target.get('l4t_release') or 'target'}.proposed.patch"
            hdr = (f"# PROPOSED for developer review - NOT applied. Source: customer package patch {pp.name} "
                   f"(sha256 {pr['sha256'][:16]}).\n# Target L4T {target.get('l4t_release')}. Contains the customer hunks that "
                   f"apply with fuzz 0; failed hunks ({sum(pr['summary'][c] for c in PKG_FAILED[1:])}) are in "
                   f"oot_migration_report.md.\n")
            (pd / name).write_text(hdr + ''.join(ph[r['hunk']][0].text([ph[r['hunk']][1]]) for r in clean))
            pr['proposal'] = {'patch': str(pd / name), 'clean_hunks': len(clean), 'status': 'PROPOSED-UNREVIEWED'}
    if sel.get('selected'):
        e = next(x for x in load_index(lib)['patches'] if x['id'] == sel['selected'])
        pf = lib / e['path']
        an = run_analyze(pf, target['source'], lib, outdir / 'oot_reference_analysis.json')
        files = parse_patch(pf.read_text(errors='replace'))
        api = api_check(files, target['source'])
        rep['kernel_api_check'] = {'identifiers_checked': len(api), 'not_found_in_target': [k for k, v in api.items() if not v]}
        hunks = {}
        hid = 0
        for f in files:
            for h in f.hunks:
                hid += 1
                hunks[hid] = (f, h)
        prop_hunks, manual = [], []
        pkg_files = parse_patch(Path(a.package_patch).read_text(errors='replace')) if a.package_patch else None
        dfile = (run / 'reports' / 'oot_reference_decisions.json') if run else None
        decisions = {d['hunk']: d for d in (json.loads(dfile.read_text()).get('decisions', [])
                                            if dfile and dfile.is_file() else [])
                     if d.get('reference') == e['id']}
        for fe in an['files']:
            if fe.get('status') in ('MISSING_FILE', 'NEW_FILE', 'FILE_EXISTS'):
                rep['changes'].append({'file': fe['path'], 'hunk': None, 'analysis': fe['status'],
                                       'category': 'incompatible' if fe['status'] == 'MISSING_FILE' else 'uncertain',
                                       'note': 'file absent in the target OOT' if fe['status'] == 'MISSING_FILE' else ''})
                continue
            for x in fe['hunks']:
                f, h = hunks[x['id']]
                ids_missing = sorted(i for i in identifiers(h.added) if api.get(i) is False) \
                    if f.path.endswith(('.c', '.h')) else []
                in_run = bool(staged) and hunk_in_tree(h, staged / f.path)
                st = x['status']
                if st in ('ALREADY_PRESENT', 'DUP_HAZARD'):
                    cat = 'already-present'
                elif in_run:
                    cat = 'migrated-in-run'
                elif x['id'] in decisions:
                    cat = 'decided-in-run'
                elif pkg_files is not None and not package_counterpart(f, h, pkg_files):
                    cat = 'not-in-package-patch'
                elif ids_missing:
                    cat = 'incompatible'
                elif st == 'CLEAN':
                    cat = 'needs-migration-clean'
                elif st in ('FUZZ_REVIEW', 'REJECT'):
                    cat = 'manual'
                else:
                    cat = 'uncertain'
                loc = None
                tf = Path(target['source']) / f.path
                ctx = [l[1:].strip() for l in h.lines if l.startswith(' ') and len(l.strip()) > 8]
                if tf.is_file() and ctx:
                    tl = tf.read_text(errors='replace').splitlines()
                    for n, line in enumerate(tl, 1):
                        if line.strip() == ctx[0]:
                            loc = f'{f.path}:{n}'
                            break
                row = {'file': f.path, 'hunk': x['id'], 'function': (re.search(r'@@[^@]*@@\s*(.*)', h.header) or [None, ''])[1][:80],
                       'analysis': st, 'category': cat, 'target_location': loc,
                       'add': [l for l in h.added if l.strip()][:12], 'remove': [l for l in h.removed if l.strip()][:12],
                       'api_not_found': ids_missing}
                if cat == 'decided-in-run':
                    row['decision'] = decisions[x['id']]
                rep['changes'].append(row)
                if cat == 'needs-migration-clean':
                    prop_hunks.append((f, h))
                if cat in ('manual', 'incompatible', 'uncertain', 'needs-migration-clean'):
                    manual.append(row)
        if run and (prop_hunks or manual):
            pd = run / 'proposed' / 'oot'
            pd.mkdir(parents=True, exist_ok=True)
            name = f"{Path(e['id']).stem}_to_L4T{target.get('l4t_release') or 'target'}.proposed.patch"
            body = ''.join(f.text([h]) for f, h in prop_hunks)
            hdr = (f"# PROPOSED for developer review - NOT applied, NOT part of the reference library.\n"
                   f"# Reference: {e['id']} ({sel['mode']}); target L4T {target.get('l4t_release')}.\n"
                   f"# Contains only hunks that apply with fuzz 0 and are not already present; manual items are in\n"
                   f"# oot_migration_report.md. Review every hunk against the target source before use.\n")
            (pd / name).write_text(hdr + body)
            rep['proposal'] = {'patch': str(pd / name), 'clean_hunks': len(prop_hunks), 'manual_items': len(manual),
                               'status': 'PROPOSED-UNREVIEWED'}
    cats = ('already-present', 'migrated-in-run', 'decided-in-run', 'not-in-package-patch', 'needs-migration-clean',
            'manual', 'incompatible', 'uncertain')
    rep['summary'] = {c: sum(1 for x in rep['changes'] if x['category'] == c) for c in cats}
    if run:
        v = {}
        for name in ('oot_patch_verify.json', 'rootfs_install_verify.json'):
            d = (run / 'reports' / name)
            if d.is_file():
                try:
                    v[name] = json.loads(d.read_text()).get('status')
                except ValueError:
                    v[name] = 'unreadable'
        rp = sorted((run / 'patches' / 'oot').glob('*.patch')) if (run / 'patches' / 'oot').is_dir() else []
        rep['run_patch'] = [{'path': str(p), 'sha256': sha256(p)} for p in rp]
        rep['verification'] = v
    pk = rep.get('package_patch')
    ref_open = any(x['category'] in ('needs-migration-clean', 'manual', 'incompatible', 'uncertain') for x in rep['changes'])
    pk_open = bool(pk) and pk['outcome'] != 'INTEGRATED'
    rep['stages'] = {
        'reference_selection': sel.get('mode'),
        'package_patch_analysis': pk['outcome'] if pk else 'NO-PACKAGE-PATCH',
        'migration_completion': ('DEVELOPER-INTERVENTION-REQUIRED' if pk and pk['outcome'] == 'DEVELOPER-INTERVENTION-REQUIRED'
                                 else 'PENDING-REVIEW' if (pk_open or ref_open)
                                 else 'COMPLETE-IN-RUN' if run and (rep['changes'] or pk) else 'N/A'),
        'target_build': ('VERIFIED' if run and rep.get('verification', {}).get('oot_patch_verify.json') == 'PASS'
                         and rep['verification'].get('rootfs_install_verify.json') == 'PASS' else 'NOT-VERIFIED')}
    rep['note'] = ('The customer patch is analysed directly against the target whether or not a library reference exists; '
                   'a reference only adds evidence and never makes a release "supported". Reference selection, package-patch '
                   'analysis, migration completion and target build are separate results.')
    write_json(outdir / 'oot_migration_report.json', rep)
    (outdir / 'oot_migration_report.md').write_text(render_md(rep))
    out = {k: rep[k] for k in ('selection', 'summary', 'stages', 'proposal')}
    if pk:
        out['package_patch'] = {k: pk.get(k) for k in ('outcome', 'next_action', 'summary', 'developer_questions', 'proposal')}
    print(json.dumps(out, indent=2))
    return 0


def render_md(r):
    t = r['target']
    L = ['# OOT migration report', '',
         f"- Target L4T: **{t.get('l4t_release') or 'unknown'}**; kernel: **{t.get('kernel_release') or t.get('kernel_source_version') or 'unknown'}**"
         f" (source `{t['source']}`)",
         f"- Reference selection: **{r['selection']['mode']}** -> `{r['selection']['selected']}`",
         f"- Reason: {r['selection']['reason']}", f"- Apply policy: {r['selection']['apply_policy']}",
         f"- Library check: {r['library_check']}"]
    pk = r.get('package_patch')
    if pk:
        L.append(f"- Customer package patch: `{pk['path']}` sha256 `{pk['sha256']}`; "
                 f"identical to library: {pk['identical_to_library'] or 'none'}")
    if pk:
        L += ['', '## Customer package patch against the target (primary analysis)',
              f"- Outcome: **{pk['outcome']}** (whole patch applies with fuzz 0: {pk['whole_patch_fuzz0_applies']})",
              f"- Next action: {pk['next_action']}", '', '| Category | Count |', '|---|---|']
        L += [f'| {k} | {v} |' for k, v in pk['summary'].items()]
        L += ['', '| # | File | Function | Analysis | Category | Target location | Reference evidence |',
              '|---|---|---|---|---|---|---|']
        for x in pk['changes']:
            L.append(f"| {x['hunk']} | `{x['file']}` | `{x.get('function', '')}` | {x['analysis']} | {x['category']} | "
                     f"{x.get('target_location') or '-'} | {', '.join(x.get('reference_evidence') or []) or '-'} |")
        for x in pk['changes']:
            if x['category'] in ('manual', 'incompatible', 'needs-developer') and x['hunk']:
                L += [f"### customer hunk {x['hunk']} — `{x['file']}` `{x.get('function', '')}` ({x['category']})",
                      f"Target location: {x.get('target_location') or 'not found'}"]
                for m, c in (x.get('api_candidates') or {}).items():
                    L.append(f"- `{m}` not in target; similar target identifiers: "
                             + (', '.join(f"`{k['identifier']}` ({k['first_seen']})" for k in c) or 'none'))
                L += ['```diff'] + [f'-{l}' for l in x.get('remove', [])] + [f'+{l}' for l in x.get('add', [])] + ['```']
        if pk['developer_questions']:
            L += ['', '### Developer intervention needed'] + [f'- {q}' for q in pk['developer_questions']]
        if pk.get('proposal'):
            L.append(f"\nProposed patch (customer clean hunks, unreviewed, not applied): `{pk['proposal']['patch']}`")
        L += ['', '## Library reference (secondary evidence)']
    for c in r['selection'].get('conflicts') or []:
        L.append(f'- Conflict: {c}')
    if r.get('kernel_api_check'):
        L.append(f"- Kernel/OOT API check: {r['kernel_api_check']['identifiers_checked']} identifiers; not found in target: "
                 f"{r['kernel_api_check']['not_found_in_target'] or 'none'}")
    L += ['', '| Category | Count |', '|---|---|'] + [f'| {k} | {v} |' for k, v in r['summary'].items()]
    L += ['', '| # | File | Function | Analysis | Category | Target location | Decision |', '|---|---|---|---|---|---|---|']
    for x in r['changes']:
        d = x.get('decision') or {}
        L.append(f"| {x['hunk']} | `{x['file']}` | `{x.get('function', '')}` | {x['analysis']} | {x['category']} | "
                 f"{x.get('target_location') or '-'} | {d.get('decision', '')} {('— ' + d['evidence']) if d.get('evidence') else ''} |")
    L += ['', '`not-in-package-patch`: the reference has this change but the customer package patch does not; it is not',
          'adopted unless the target needs it (then record it in reports/oot_reference_decisions.json with evidence).']
    man = [x for x in r['changes'] if x['category'] in ('manual', 'incompatible', 'uncertain', 'needs-migration-clean')]
    if man:
        L += ['', '## Changes requiring migration / review']
        for x in man:
            L += [f"### hunk {x['hunk']} — `{x['file']}` `{x.get('function', '')}` ({x['category']})",
                  f"Target location: {x.get('target_location') or 'not found: locate by meaning'}"
                  + (f"; API not found in target: {x['api_not_found']}" if x.get('api_not_found') else ''),
                  '```diff'] + [f'-{l}' for l in x.get('remove', [])] + [f'+{l}' for l in x.get('add', [])] + ['```']
    if r.get('proposal'):
        L += ['', f"Proposed patch (unreviewed, not applied): `{r['proposal']['patch']}`"]
    if r.get('run_patch') is not None:
        L += ['', '## Run', f"- Run OOT patch: {[p['path'] for p in r['run_patch']] or 'none'}",
              f"- Verification: {r.get('verification')}"]
    s = r['stages']
    L += ['', '## Stages', f"- Reference selection: {s['reference_selection']}",
          f"- Customer package patch analysis: {s.get('package_patch_analysis')}",
          f"- Migration completion: {s['migration_completion']}", f"- Target build: {s['target_build']}", '', r['note'], '']
    return '\n'.join(L)


# ------------------------------------------------------------------------------------------- maintenance
def cmd_add(a):
    """Copy unchanged into L4T<ver>/ when a baseline with a release file verifies the version, else unverified/."""
    lib = library_dir()
    src = a.patch.resolve()
    idx = load_index(lib)
    if any(e['id'] == src.name for e in idx['patches']):
        sys.exit(f'{src.name}: already in the library; library patches are never overwritten (use a new file name)')
    if any(e['sha256'] == sha256(src) for e in idx['patches']):
        sys.exit(f'{src.name}: identical bytes already indexed; not added twice')
    text = src.read_text(errors='replace')
    if not parse_patch(text):
        sys.exit(f'{src}: not a unified diff')
    ev, rel, kv = evidence_for({'base_blobs': base_blobs(text)}, a.baseline)
    dest = lib / (f'L4T{rel}' if rel else 'unverified') / src.name
    if dest.exists():
        sys.exit(f'{dest}: exists; never overwritten')
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    if sha256(dest) != sha256(src):
        dest.unlink()
        sys.exit('copy verification failed')
    e = make_entry(dest, lib)
    e.update(version_evidence=ev, source_l4t=rel, source_jetpack=None,
             kernel_line=('.'.join(kv.split('.')[:2]) if kv else None),
             provenance={'original_filename': src.name, 'original_sha256': sha256(src),
                         'original_mtime': datetime.datetime.fromtimestamp(src.stat().st_mtime).date().isoformat(),
                         'added': now(), 'added_by': a.by, 'source': a.provenance or 'not stated'},
             support_status='historical-reference' if a.historical else 'unvalidated', validations=[],
             notes=list(a.note))
    if rel:
        rm = (load_reference_map().get('releases') or {}).get(rel) or {}
        e['source_jetpack'] = rm.get('jetpack')
        e['source_jetpack_evidence'] = rm.get('evidence') if rm else None
    idx['patches'].append(e)
    save_index(idx, lib)
    print(json.dumps({k: e[k] for k in ('id', 'path', 'sha256', 'source_l4t', 'version_evidence', 'support_status')}, indent=2))
    return 0


def portable(path):
    """Location label safe for the distributed index: workspace-relative or the last path parts, never absolute."""
    from common import workspace_root
    p = Path(path).resolve()
    try:
        return 'workspace:' + str(p.relative_to(workspace_root()))
    except ValueError:
        return '.../' + '/'.join(p.parts[-4:])


def cmd_validate(a):
    lib = library_dir()
    idx = load_index(lib)
    e = next((x for x in idx['patches'] if x['id'] == a.id), None)
    if not e:
        sys.exit(f'{a.id}: not indexed')
    f = lib / e['path']
    if sha256(f) != e['sha256']:
        sys.exit(f'{a.id}: checksum mismatch; refusing to validate a modified library patch')
    hits, frac = blob_match(e['base_blobs'], a.baseline)
    clean, out = dry_run(f, a.baseline)
    rel = tree_release(a.baseline)
    v = {'time': now(), 'baseline': portable(a.baseline), 'baseline_release': rel,
         'baseline_blob_match': round(frac, 3), 'applies_fuzz0': clean, 'by': a.by,
         'result': 'PASS' if frac == 1.0 and clean else 'FAIL'}
    if not clean:
        v['patch_output'] = out
    e.setdefault('validations', []).append(v)
    if v['result'] == 'PASS':
        ev, rel2, kv = evidence_for(e, a.baseline)
        if EVIDENCE_RANK[ev['level']] >= EVIDENCE_RANK.get(e['version_evidence']['level'], 0):
            e['version_evidence'] = ev
            e['source_l4t'] = rel2 or e.get('source_l4t')
            e['kernel_line'] = '.'.join(kv.split('.')[:2]) if kv else e.get('kernel_line')
        if e['support_status'] in ('unvalidated', 'historical-reference') and rel2:
            e['support_status'] = 'baseline-validated'
    save_index(idx, lib)
    print(json.dumps(v, indent=2))
    return 0 if v['result'] == 'PASS' else 1


def cmd_attest(a):
    """Record a developer's statement that a patch was verified on L4T <ver>; move it unverified/ -> L4T<ver>/.

    Bytes are never changed (sha256 checked before and after the move). Refused when blob evidence already
    proves a different release, when the destination exists, or without --by. support_status is NOT changed:
    attestation establishes the version label, not support (validate/promote do that)."""
    lib = library_dir()
    idx = load_index(lib)
    e = next((x for x in idx['patches'] if x['id'] == a.id), None)
    if not e:
        sys.exit(f'{a.id}: not indexed')
    if not re.fullmatch(r'\d+\.\d+(\.\d+)?', a.l4t):
        sys.exit(f'--l4t {a.l4t}: not an L4T release number')
    if e['version_evidence']['level'] == 'baseline-blob-verified':
        if e.get('source_l4t') != a.l4t:
            sys.exit(f"{a.id}: blob evidence proves L4T {e.get('source_l4t')}; attestation of {a.l4t} refused")
        sys.exit(f'{a.id}: already blob-verified as L4T {a.l4t}; nothing to attest')
    src = lib / e['path']
    if not src.is_file() or sha256(src) != e['sha256']:
        sys.exit(f'{a.id}: file missing or checksum mismatch; refusing')
    dest = lib / f'L4T{a.l4t}' / src.name
    if dest != src:
        if dest.exists():
            sys.exit(f'{dest}: exists; never overwritten')
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        if sha256(dest) != e['sha256']:
            dest.unlink()
            sys.exit('copy verification failed; nothing moved')
        src.unlink()
        if src.parent != lib and not any(src.parent.iterdir()):
            src.parent.rmdir()
    prev = e['version_evidence']
    lab = (e.get('label') or {}).get('l4t')
    e['path'] = str(dest.relative_to(lib))
    e['source_l4t'] = a.l4t
    e['version_evidence'] = {'level': 'developer-attested', 'attested_by': a.by, 'time': now(),
                             'detail': a.detail or 'developer states the patch was verified on this release',
                             'previous': prev}
    rm = (load_reference_map().get('releases') or {}).get(a.l4t) or {}
    e['source_jetpack'] = a.jetpack or rm.get('jetpack')
    e['source_jetpack_evidence'] = 'developer-attested' if a.jetpack else rm.get('evidence')
    e['kernel_line'] = e.get('kernel_line') or rm.get('kernel')
    if lab and lab != a.l4t:
        e.setdefault('notes', []).append(f'attested L4T {a.l4t} differs from filename label L4T {lab}')
    save_index(idx, lib)
    print(json.dumps({k: e[k] for k in ('id', 'path', 'sha256', 'source_l4t', 'source_jetpack', 'version_evidence',
                                        'support_status')}, indent=2))
    return 0


def cmd_promote(a):
    lib = library_dir()
    idx = load_index(lib)
    e = next((x for x in idx['patches'] if x['id'] == a.id), None)
    if not e:
        sys.exit(f'{a.id}: not indexed')
    if e['support_status'] != 'baseline-validated':
        sys.exit(f"{a.id}: support_status {e['support_status']}: only a baseline-validated reference can be promoted")
    if not a.reviewed_by or not a.build_evidence:
        sys.exit('promote needs --reviewed-by and --build-evidence (a passing target build of the migrated change)')
    e['support_status'] = 'supported'
    e['promotion'] = {'time': now(), 'reviewed_by': a.reviewed_by, 'build_evidence': a.build_evidence,
                      'hardware_validation': a.hardware_validation or 'not recorded'}
    save_index(idx, lib)
    print(json.dumps({'id': e['id'], 'support_status': e['support_status'], 'promotion': e['promotion']}, indent=2))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)
    x = s.add_parser('check')
    x.set_defaults(fn=lambda a: (print(json.dumps(check(), indent=2)), 0 if check()['status'] == 'PASS' else 1)[1])
    for name in ('select', 'report'):
        x = s.add_parser(name)
        g = x.add_mutually_exclusive_group(required=True)
        g.add_argument('--bsp', type=Path, help='target Linux_for_Tegra (release + kernel detected from it)')
        g.add_argument('--tree', type=Path, help='target source dir (Linux_for_Tegra/source) when no full BSP')
        x.add_argument('--target-l4t', help='only when the tree has no release file and the user stated it')
        if name == 'select':
            x.add_argument('--json', type=Path)
            x.set_defaults(fn=lambda a: (lambda d: (write_json(a.json, d) if a.json else None,
                                                    print(json.dumps(d, indent=2)), 0)[2])(
                select(dict(detect_target(a.bsp, a.tree), **({'l4t_release': a.target_l4t} if a.target_l4t else {})))))
        else:
            x.add_argument('--run', type=Path)
            x.add_argument('--out-dir', type=Path, default=Path('.'))
            x.add_argument('--package-patch', type=Path, help="the customer package's OOT patch (compared, not applied)")
            x.set_defaults(fn=report)
    x = s.add_parser('add')
    x.add_argument('--patch', type=Path, required=True)
    x.add_argument('--historical', action='store_true', help='existing historical patch (support_status historical-reference)')
    x.add_argument('--note', action='append', default=[], help='evidence-backed note (e.g. identical to a package patch)')
    x.add_argument('--baseline', type=Path, help='source tree the patch was made on (evidence: blobs + release file)')
    x.add_argument('--provenance', help='where the patch comes from (no personal/internal paths)')
    x.add_argument('--by', required=True)
    x.set_defaults(fn=cmd_add)
    x = s.add_parser('validate')
    x.add_argument('--id', required=True)
    x.add_argument('--baseline', type=Path, required=True)
    x.add_argument('--by', required=True)
    x.set_defaults(fn=cmd_validate)
    x = s.add_parser('attest', help='developer-attested release for a patch (moves it to L4T<ver>/, bytes unchanged)')
    x.add_argument('--id', required=True)
    x.add_argument('--l4t', required=True)
    x.add_argument('--jetpack', help='JetPack release the developer states for it')
    x.add_argument('--detail', help='what the verification was (e.g. built + tested on that BSP)')
    x.add_argument('--by', required=True)
    x.set_defaults(fn=cmd_attest)
    x = s.add_parser('promote')
    x.add_argument('--id', required=True)
    x.add_argument('--reviewed-by')
    x.add_argument('--build-evidence')
    x.add_argument('--hardware-validation')
    x.set_defaults(fn=cmd_promote)
    a = ap.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == '__main__':
    main()
