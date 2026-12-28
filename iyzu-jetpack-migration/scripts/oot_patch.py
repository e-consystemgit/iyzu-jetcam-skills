#!/usr/bin/env python3
"""OOT / generic patch analysis, staged application, regeneration and verification.

Historical patches are patch-only evidence. The target BSP source is authoritative.

  scan-refs   classify the patch-only reference repository; label conflicts; identical groups
  analyze     per-hunk status of a patch against a target tree (read-only)
  snapshot    copy pristine target files (from the ORIGINAL BSP) into a run baseline dir
  apply-hunks apply only selected hunks (reviewed) to a STAGING tree, exact or recorded fuzz
  regen       generate a git-style patch: baseline dir -> staging tree
  verify      apply a patch to a fresh copy of the baseline with zero fuzz and compare to staging

Hunk statuses (analyze):
  ALREADY_PRESENT  reverse-applies, or the hunk's resulting text already exists in the target
  DUP_HAZARD       forward dry-run "succeeds" but the added lines already exist in the target file
  CLEAN            applies with fuzz 0 (offset allowed)
  FUZZ_REVIEW      applies only with fuzz > 0 -> context differs; human review required
  LIKELY_PRESENT   does not apply, but every added line already exists in the target -> verify, usually drop
  REJECT           does not apply -> manual migration against target source
  NEW_FILE / FILE_EXISTS / MISSING_FILE for whole-file cases
"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_reference_map, normalized_patch, parse_patch, sha256, write_json  # noqa: E402

LABEL_RE = re.compile(r'L4T(?P<l4t>\d+\.\d+(?:\.\d+)?)[_-]JP(?P<jp>\d+(?:\.\d+)*)', re.I)


def emit(o):
    print(json.dumps(o, indent=2))


def run_patch(tree, text, *opts):
    p = subprocess.run(['patch', '-p1', '-d', str(tree), '--no-backup-if-mismatch', *opts],
                       input=text, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def norm(s):
    # Whitespace-insensitive comparison: 'for(i = 0;' == 'for (i=0;'
    return re.sub(r'\s+', '', s)


def contains_block(haystack_lines, block):
    """True if block (list of lines, whitespace-normalized) occurs contiguously."""
    hs = [norm(l) for l in haystack_lines]
    bl = [norm(l) for l in block if norm(l)]
    if not bl:
        return False
    hs = [l for l in hs if l]
    n = len(bl)
    for i in range(len(hs) - n + 1):
        if hs[i:i + n] == bl:
            return True
    return False


def significant(lines):
    return [norm(l) for l in lines if len(norm(l)) > 3 and norm(l) not in ('#endif', '{', '}', '#else', 'return0;', 'break;')]


# ---------------------------------------------------------------------------------------
def scan_refs(a):
    refs = sorted(p for p in a.refs.rglob('*') if p.suffix in ('.patch', '.diff') and p.is_file())
    refmap = load_reference_map()
    rows, groups = [], {}
    cmp_norm = normalized_patch(a.compare.read_text(errors='replace')) if a.compare else None
    cmp_files = {f.path: f for f in parse_patch(a.compare.read_text(errors='replace'))} if a.compare else {}
    for p in refs:
        text = p.read_text(errors='replace')
        nh = hashlib.sha256(normalized_patch(text).encode()).hexdigest()
        groups.setdefault(nh, []).append(p.name)
        m = LABEL_RE.search(p.name) or LABEL_RE.search(p.parent.name)
        lab = m.groupdict() if m else {}
        conflicts = []
        if lab:
            rel = refmap['releases'].get(lab['l4t'])
            if rel is None:
                conflicts.append(f"L4T {lab['l4t']} not in reference-map releases")
            elif rel.get('evidence') == 'label-only':
                conflicts.append(f"L4T {lab['l4t']} = JP {rel['jetpack']} is label-only (unverified)")
            elif not lab['jp'].rstrip('.0').startswith(rel['jetpack'].rstrip('.0')) and \
                    lab['jp'] not in (rel['jetpack'], rel['jetpack'] + '.0'):
                conflicts.append(f"label JP {lab['jp']} but reference-map says L4T {lab['l4t']} = JP {rel['jetpack']} ({rel['evidence']})")
        files = parse_patch(text)
        row = {'file': str(p), 'label': lab, 'sha256': sha256(p), 'normalized_sha256': nh,
               'touches': [f.path for f in files], 'hunks': sum(len(f.hunks) for f in files),
               'label_conflicts': conflicts}
        if a.compare:
            row['identical_to_compare'] = normalized_patch(text) == cmp_norm
            per = {}
            for f in files:
                if f.path in cmp_files:
                    x = '\n'.join(l for h in f.hunks for l in h.lines if l[:1] in '+-')
                    y = '\n'.join(l for h in cmp_files[f.path].hunks for l in h.lines if l[:1] in '+-')
                    per[f.path] = round(difflib.SequenceMatcher(None, x, y).ratio(), 3)
            row['change_similarity_per_file'] = per
            row['files_only_in_ref'] = sorted(set(row['touches']) - set(cmp_files))
            row['files_only_in_compare'] = sorted(set(cmp_files) - set(row['touches']))
        rows.append(row)
    dup = [g for g in groups.values() if len(g) > 1]
    for g in dup:
        for r in rows:
            if Path(r['file']).name in g:
                r['label_conflicts'].append(f'content identical to {sorted(set(g) - {Path(r["file"]).name})}')
    out = {'reference_dir': str(a.refs), 'kind': 'patch-only (no NVIDIA source trees)', 'patches': rows,
           'identical_groups': dup}
    if a.compare:
        out['compare'] = str(a.compare)
        out['identical_matches'] = [Path(r['file']).name for r in rows if r.get('identical_to_compare')]
    if a.json:
        write_json(a.json, out)
    emit(out)


# ---------------------------------------------------------------------------------------
def ref_hunk_index(refs_dir):
    idx = []
    if not refs_dir:
        return idx
    for p in sorted(Path(refs_dir).rglob('*.patch')):
        for f in parse_patch(p.read_text(errors='replace')):
            for h in f.hunks:
                idx.append((p.name, f.path, h.header, set(significant(h.added)), set(significant(h.removed))))
    return idx


def analyze(a):
    tree = a.tree.resolve()
    files = parse_patch(a.patch.read_text(errors='replace'))
    refs = ref_hunk_index(a.refs)
    report = {'patch': str(a.patch), 'patch_sha256': sha256(a.patch), 'target_tree': str(tree), 'files': [],
              'note': 'Dry-run only; nothing written. Statuses are evidence for review, not decisions.'}
    hid = 0
    for f in files:
        target = tree / f.path
        fe = {'path': f.path, 'hunks': []}
        if f.is_new:
            fe['status'] = 'FILE_EXISTS' if target.exists() else 'NEW_FILE'
            if target.exists():
                cur = target.read_text(errors='replace').splitlines()
                new = [l[1:] for h in f.hunks for l in h.lines if l.startswith('+')]
                fe['identical_to_existing'] = cur == new
            report['files'].append(fe)
            continue
        if not target.is_file():
            fe['status'] = 'MISSING_FILE'
            report['files'].append(fe)
            continue
        tlines = target.read_text(errors='replace').splitlines()
        tset = set(norm(l) for l in tlines)
        for h in f.hunks:
            hid += 1
            single = f.text([h])
            rc0, out0 = run_patch(tree, single, '--dry-run', '-F0', '-N', '-f')
            rcr, outr = run_patch(tree, single, '--dry-run', '-R', '-F0', '-f')
            rc2, out2 = run_patch(tree, single, '--dry-run', '-F2', '-N', '-f')  # -F3 on 3-line context = no context
            add_sig = significant(h.added)
            present = [l for l in add_sig if l in tset]
            result_present = contains_block(tlines, h.new_text) and bool(add_sig)
            if rcr == 0 or result_present:
                st = 'ALREADY_PRESENT'
            elif add_sig and len(present) == len(add_sig) and (rc0 == 0 or rc2 == 0):
                st = 'DUP_HAZARD'
            elif rc0 == 0:
                st = 'CLEAN'
            elif rc2 == 0:
                st = 'FUZZ_REVIEW'
            elif add_sig and len(present) == len(add_sig) and not h.removed:
                st = 'LIKELY_PRESENT'   # context differs, but every added line already exists in target
            else:
                st = 'REJECT'
            off = re.search(r'offset (-?\d+)', out0 if rc0 == 0 else out2)
            fz = re.search(r'fuzz (\d+)', out2)
            ev = []
            hs_add, hs_rem = set(add_sig), set(significant(h.removed))
            for name, path, hdr, radd, rrem in refs:
                if path != f.path or not (hs_add or hs_rem):
                    continue
                inter = len((hs_add & radd)) + len(hs_rem & rrem)
                tot = len(hs_add | hs_rem)
                if tot and inter / tot >= 0.5:
                    if not any(e['ref'] == name for e in ev):
                        ev.append({'ref': name, 'ref_hunk': hdr, 'overlap': round(inter / tot, 2)})
            fe['hunks'].append({'id': hid, 'header': h.header, 'status': st,
                                'offset': int(off[1]) if off else 0, 'fuzz_needed': int(fz[1]) if fz and rc0 else 0,
                                'added_lines': len(h.added), 'removed_lines': len(h.removed),
                                'added_already_in_target': f'{len(present)}/{len(add_sig)}',
                                'historical_evidence': ev,
                                'added_preview': [l for l in h.added if l.strip()][:6]})
        sts = [x['status'] for x in fe['hunks']]
        fe['status'] = 'ALL_CLEAN' if all(s == 'CLEAN' for s in sts) else 'REVIEW'
        report['files'].append(fe)
    allh = [h for f in report['files'] for h in f['hunks']]
    report['summary'] = {s: sum(1 for h in allh if h['status'] == s) for s in
                         ('CLEAN', 'FUZZ_REVIEW', 'REJECT', 'ALREADY_PRESENT', 'LIKELY_PRESENT', 'DUP_HAZARD')}
    report['summary']['new_files'] = sum(1 for f in report['files'] if f.get('status') == 'NEW_FILE')
    report['summary']['missing_files'] = sum(1 for f in report['files'] if f.get('status') == 'MISSING_FILE')
    rc, out = run_patch(tree, a.patch.read_text(errors='replace'), '--dry-run', '-F0', '-N', '-f')
    report['whole_patch_fuzz0_applies'] = rc == 0
    if a.json:
        write_json(a.json, report)
    if a.brief:
        for f in report['files']:
            print(f"{f['status']:<12} {f['path']}")
            for h in f['hunks']:
                print(f"   #{h['id']:<3} {h['status']:<15} off={h['offset']:<5} in-target={h['added_already_in_target']:<6} "
                      f"refs={[e['ref'] for e in h['historical_evidence']]}  {h['header'][:70]}")
        print(json.dumps(report['summary']), 'whole_patch_fuzz0_applies=', report['whole_patch_fuzz0_applies'])
    else:
        emit(report)


# ---------------------------------------------------------------------------------------
def require_staging(tree):
    t = tree.resolve()
    for c in [t] + list(t.parents):
        if (c / '.porting-staging').is_file():
            return c
    raise ValueError(f'{t} is not inside a staging workspace (.porting-staging marker missing)')


def snapshot(a):
    src, out = a.original.resolve(), a.out.resolve()
    if (src / '.porting-staging').exists():
        raise ValueError('--original must be the untouched original tree, not staging')
    paths = list(a.file)
    for p in a.from_patch:
        paths += [f.path for f in parse_patch(p.read_text(errors='replace'))]
    rows = []
    for rel in sorted(set(paths)):
        s, d = src / rel, out / rel
        if d.exists():
            rows.append({'path': rel, 'status': 'already-snapshotted', 'sha256': sha256(d)})
            continue
        if s.is_file():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            rows.append({'path': rel, 'status': 'copied', 'sha256': sha256(d)})
        else:
            rows.append({'path': rel, 'status': 'absent-in-original (new file)'})
    manifest = out / 'SNAPSHOT.json'
    old = json.loads(manifest.read_text()) if manifest.exists() else {'original': str(src), 'files': []}
    seen = {r['path'] for r in old['files']}
    old['files'] += [r for r in rows if r['path'] not in seen]
    write_json(manifest, old)
    emit({'baseline': str(out), 'files': rows})


def library_guard(patch, selection):
    """A bundled library patch is reference evidence: it may be applied (hunk by hunk, after review) only when the
    run's oot_library selection says EXACT-BASELINE for that very patch. Never to a newer/other release."""
    from oot_library import library_dir, load_index
    h = sha256(patch)
    hit = next((e for e in load_index()['patches'] if e['sha256'] == h), None)
    inside = library_dir() in Path(patch).resolve().parents
    if not hit and not inside:
        return
    name = hit['id'] if hit else Path(patch).name
    sel = json.loads(Path(selection).read_text()) if selection and Path(selection).is_file() else None
    if not sel or sel.get('mode') != 'EXACT-BASELINE' or sel.get('selected') != name:
        raise ValueError(f'{name} is a bundled OOT reference patch: refusing to apply it '
                         f"(selection: {sel and sel.get('mode')!r} -> {sel and sel.get('selected')!r}). Reference "
                         'patches are applied only for an EXACT-BASELINE selection of that patch '
                         '(oot_library.py select/report, --selection <run>/reports/oot_reference_selection.json); '
                         'otherwise migrate from the migration report / reviewed proposal.')


def apply_hunks(a):
    tree = a.tree.resolve()
    require_staging(tree)
    library_guard(a.patch, a.selection)
    files = parse_patch(a.patch.read_text(errors='replace'))
    sel = set(a.hunk)
    hid, log = 0, []
    for f in files:
        chosen = []
        for h in f.hunks:
            hid += 1
            if hid in sel:
                chosen.append((hid, h))
        if f.is_new and (a.new_files or f.path in a.new_file):
            rc, out = run_patch(tree, f.text(), '-F0', '-N')
            log.append({'file': f.path, 'new_file': True, 'rc': rc, 'out': out.strip()})
            continue
        for i, h in chosen:
            rc, out = run_patch(tree, f.text([h]), f'-F{a.fuzz}', '-N')
            log.append({'hunk': i, 'file': f.path, 'rc': rc, 'out': out.strip()})
    if a.log:
        write_json(a.log, log)
    emit(log)
    if any(x['rc'] for x in log):
        sys.exit(1)


def regen(a):
    base, tree = a.baseline.resolve(), a.tree.resolve()
    require_staging(tree)
    rels = list(a.file)
    if not rels:
        rels = [str(p.relative_to(base)) for p in sorted(base.rglob('*')) if p.is_file() and p.name != 'SNAPSHOT.json']
    rels += list(a.new_file)
    chunks = []
    for rel in rels:
        old, new = base / rel, tree / rel
        ol = old.read_text(errors='replace').splitlines(True) if old.is_file() else []
        nl = new.read_text(errors='replace').splitlines(True) if new.is_file() else []
        if ol == nl:
            continue
        d = list(difflib.unified_diff(ol, nl, fromfile='/dev/null' if not old.is_file() else f'a/{rel}',
                                      tofile=f'b/{rel}' if new.is_file() else '/dev/null', n=3))
        if not d:
            continue
        hdr = f'diff --git a/{rel} b/{rel}\n'
        if not old.is_file():
            hdr += 'new file mode 100644\n'
        body = ''.join(l if l.endswith('\n') else l + '\n\\ No newline at end of file\n' for l in d)
        chunks.append(hdr + body)
    text = ''.join(chunks)
    a.out.write_text(text)
    emit({'patch': str(a.out), 'files': len(chunks), 'sha256': sha256(a.out), 'bytes': len(text)})


def verify(a):
    base, tree = a.baseline.resolve(), a.tree.resolve() if a.tree else None
    with tempfile.TemporaryDirectory(prefix='verify-') as td:
        td = Path(td)
        for p in base.rglob('*'):
            if p.is_file() and p.name != 'SNAPSHOT.json':
                d = td / p.relative_to(base)
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, d)
        rc, out = run_patch(td, a.patch.read_text(errors='replace'), '-F0', '-N')
        fuzz = 'fuzz' in out
        cmp = []
        if tree:
            for f in parse_patch(a.patch.read_text(errors='replace')):
                x, y = td / f.path, tree / f.path
                cmp.append({'path': f.path, 'matches_staging': x.is_file() and y.is_file() and x.read_bytes() == y.read_bytes()})
        res = {'patch': str(a.patch), 'baseline': str(base), 'applies_fuzz0': rc == 0 and not fuzz,
               'patch_output': out.strip().splitlines(), 'result_matches_staging': cmp,
               'status': 'PASS' if rc == 0 and not fuzz and all(c['matches_staging'] for c in cmp) else 'FAIL'}
    if a.json:
        write_json(a.json, res)
    emit(res)
    if res['status'] != 'PASS':
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)
    from oot_library import library_dir
    c = s.add_parser('scan-refs'); c.add_argument('--refs', type=Path, default=library_dir(),
                                                  help='default: the bundled library references/oot')
    c.add_argument('--compare', type=Path, help='Customer patch to compare against every reference')
    c.add_argument('--json', type=Path); c.set_defaults(fn=scan_refs)
    c = s.add_parser('analyze'); c.add_argument('--patch', type=Path, required=True)
    c.add_argument('--tree', type=Path, required=True, help='Target tree root the patch paths are relative to')
    c.add_argument('--refs', type=Path, default=library_dir(),
                   help='Historical patch dir for per-hunk evidence (default: bundled references/oot)')
    c.add_argument('--json', type=Path); c.add_argument('--brief', action='store_true'); c.set_defaults(fn=analyze)
    c = s.add_parser('snapshot'); c.add_argument('--original', type=Path, required=True)
    c.add_argument('--out', type=Path, required=True); c.add_argument('--file', action='append', default=[])
    c.add_argument('--from-patch', type=Path, action='append', default=[]); c.set_defaults(fn=snapshot)
    c = s.add_parser('apply-hunks'); c.add_argument('--patch', type=Path, required=True)
    c.add_argument('--tree', type=Path, required=True); c.add_argument('--hunk', type=int, action='append', default=[])
    c.add_argument('--fuzz', type=int, default=0); c.add_argument('--new-files', action='store_true')
    c.add_argument('--new-file', action='append', default=[]); c.add_argument('--log', type=Path)
    c.add_argument('--selection', type=Path, help='oot_reference_selection.json (needed only for bundled library patches)')
    c.set_defaults(fn=apply_hunks)
    c = s.add_parser('regen'); c.add_argument('--baseline', type=Path, required=True)
    c.add_argument('--tree', type=Path, required=True); c.add_argument('--out', type=Path, required=True)
    c.add_argument('--file', action='append', default=[]); c.add_argument('--new-file', action='append', default=[])
    c.set_defaults(fn=regen)
    c = s.add_parser('verify'); c.add_argument('--patch', type=Path, required=True)
    c.add_argument('--baseline', type=Path, required=True); c.add_argument('--tree', type=Path)
    c.add_argument('--json', type=Path); c.set_defaults(fn=verify)
    a = ap.parse_args()
    try:
        a.fn(a)
    except (ValueError, OSError) as e:
        ap.exit(2, f'Error: {e}\n')


if __name__ == '__main__':
    main()
