#!/usr/bin/env python3
"""Discover and inventory an e-con customer camera release package (read-only).

Accepts a package directory or a .tar.gz/.tgz/.tar archive. Archives are extracted
into --extract-to (must be a new or empty directory outside the archive's folder).
No script from the package is executed. Output: JSON inventory (+ optional markdown).
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import elf_arch, load_reference_map, md5, parse_patch, sha256  # noqa: E402

NAME_RE = re.compile(
    r'(?P<product>e-?CAM[\w]+?)_(?P<platforms>JETSON[\w]*?)_L4T(?P<l4t>\d+\.\d+(?:\.\d+)?)'
    r'(?:_(?P<date>\d{1,2}-[A-Z]{3}-\d{4}))?(?:_(?P<rev>R\d+))?(?:_(?P<rc>RC\d+))?', re.I)
INNER_RE = re.compile(r'(?P<product>e-?CAM\w+?)_L4T(?P<l4t>[\d.]+)_JP(?P<jp>[\d.]+)_(?P<platforms>[\w-]+?)_(?P<rev>R\d+)', re.I)


def safe_extract(archive, dest):
    with tarfile.open(archive) as tf:
        for m in tf.getmembers():
            target = (dest / m.name).resolve()
            if not str(target).startswith(str(dest.resolve()) + '/') and target != dest.resolve():
                raise ValueError(f'Unsafe path in archive: {m.name}')
            if m.issym() or m.islnk():
                link = (target.parent / m.linkname).resolve()
                if not str(link).startswith(str(dest.resolve())):
                    raise ValueError(f'Unsafe link in archive: {m.name} -> {m.linkname}')
            if m.isdev():
                raise ValueError(f'Device node in archive: {m.name}')
        tf.extractall(dest)


def classify_patch(path):
    text = path.read_text(errors='replace')
    files = parse_patch(text)
    paths = [f.path for f in files]
    kind = 'unknown'
    if any(p.startswith('hardware/') or p.endswith(('.dts', '.dtsi')) for p in paths):
        kind = 'dtb'
    if any(p.startswith('nvidia-oot/') for p in paths):
        kind = 'oot'
    if all(f.is_new for f in files) and any(p.endswith('.c') for p in paths) and not any(p.startswith('nvidia-oot/') for p in paths):
        kind = 'module'
    name_kind = next((k for k in ('oot', 'dtb', 'module') if re.search(rf'_{k}\.(patch|diff)$', path.name)), None)
    return {'path': str(path), 'sha256': sha256(path), 'kind_by_content': kind, 'kind_by_name': name_kind,
            'kind_conflict': bool(name_kind and name_kind != kind),
            'files': [{'path': f.path, 'new': f.is_new, 'deleted': f.is_deleted, 'hunks': len(f.hunks),
                       'added_lines': sum(len(h.added) for h in f.hunks),
                       'removed_lines': sum(len(h.removed) for h in f.hunks)} for f in files]}


FW_LITERAL = re.compile(r'"([\w.-]+\.(?:bin|fw|hex))"')
FW_INCLUDE = re.compile(r'#\s*include\s*"([\w.-]+\.(?:bin|fw|hex))"')
FW_CMP = re.compile(r'\bstrn?(?:case)?cmp\s*\([^;]*$')


def fw_literal_uses(text):
    """Classify every quoted *.bin/*.fw/*.hex literal by how it is used.

    Returns (used, compared_only, embedded):
      used          a literal used as a value somewhere (assignment, #define, table, call argument):
                    a name the driver may request at run time
      compared_only every occurrence is an operand of strcmp/strncmp/strcasecmp (the driver only
                    compares a DT-provided name against it, e.g. per-sensor-variant branches)
      embedded      `#include "x.bin"` (compiled into the module) or a file the patch itself adds
                    (+++ b/<dir>/x.bin): never loaded from /lib/firmware
    """
    embedded = set(FW_INCLUDE.findall(text))
    embedded |= {Path(m).name for m in re.findall(r'^\+\+\+ b/(\S+\.(?:bin|fw|hex))\s*$', text, re.M)}
    used, compared = set(), set()
    for line in text.splitlines():
        if line.startswith(('+++', '---')) or FW_INCLUDE.search(line):
            continue
        for m in FW_LITERAL.finditer(line):
            name = m.group(1)
            if FW_CMP.search(line[:m.start()]):
                compared.add(name)
            else:
                used.add(name)
    return used, compared - used, embedded


def fw_requests_from_patch(text):
    """Firmware names a driver/DT will request: DT firmware-name props, request_firmware literal args,
    and *.bin/*.fw/*.hex literals used as values. Literals that only appear as strcmp operands, and
    files compiled in via #include or added by the patch itself, are reported separately (not required).
    Returns (required, dynamic, compared_only, embedded)."""
    names = set(re.findall(r'(?:mcu_fw_name|firmware-name|fw_name)\s*=\s*"([^"]+)"', text))
    names |= set(re.findall(r'request_firmware\w*\s*\([^,]+,\s*"([^"]+)"', text))
    used, compared_only, embedded = fw_literal_uses(text)
    names |= used
    names -= embedded
    dynamic = bool(re.search(r'request_firmware\w*\s*\([^,]+,\s*[A-Za-z_]\w*\s*,', text))
    return sorted(names), dynamic, sorted(compared_only - names), sorted(embedded)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('package', type=Path, help='Package directory or archive')
    ap.add_argument('--extract-to', type=Path, help='New/empty dir for archive extraction')
    ap.add_argument('--extract-inner', action='store_true', help='Also extract nested release tarballs (into <extract-to>/inner/)')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()

    pkg = a.package.resolve()
    r = {'input': str(pkg), 'blockers': [], 'ambiguities': [], 'notes': []}
    if pkg.is_file():
        if not a.extract_to:
            raise SystemExit('Archive given: --extract-to is required')
        dest = a.extract_to.resolve()
        if dest.exists() and any(dest.iterdir()):
            raise SystemExit(f'{dest} is not empty; refusing to extract over existing files')
        if dest == pkg.parent or pkg.parent in dest.parents and dest.parent == pkg.parent and False:
            pass
        dest.mkdir(parents=True, exist_ok=True)
        r['archive_sha256'] = sha256(pkg)
        safe_extract(pkg, dest)
        r['extracted_to'] = str(dest)
        tops = [p for p in dest.iterdir()]
        root = tops[0] if len(tops) == 1 and tops[0].is_dir() else dest
    else:
        root = pkg
    r['package_root'] = str(root)

    files = sorted(p for p in root.rglob('*') if p.is_file() and not p.is_symlink())
    r['symlinks'] = [str(p.relative_to(root)) for p in root.rglob('*') if p.is_symlink()]
    inv = []
    for p in files:
        rel = str(p.relative_to(root))
        e = {'path': rel, 'bytes': p.stat().st_size, 'sha256': sha256(p)}
        arch = elf_arch(p)
        if arch:
            e['elf'] = arch
        inv.append(e)
    r['inventory'] = inv

    # Identity from names (unverified) -------------------------------------------------
    m = NAME_RE.search(root.name) or NAME_RE.search(pkg.name)
    ident = {k: v for k, v in (m.groupdict().items() if m else []) if v}
    ident['source'] = 'package directory/archive name (label, not proof)'
    plat_map = {'ONX': 'Jetson Orin NX', 'ONANO': 'Jetson Orin Nano', 'AGX': 'Jetson AGX Orin', 'NX': 'Jetson Xavier NX',
                'NANO': 'Jetson Nano', 'THOR': 'Jetson AGX Thor'}
    if 'platforms' in ident:
        toks = ident['platforms'].upper().replace('JETSON_', '').split('_')
        ident['platform_list'] = [plat_map.get(t, t) for t in toks if t]
    r['identity_from_name'] = ident

    # Group files -----------------------------------------------------------------------
    def under(*names):
        return [p for p in files if any(part.lower() in names for part in p.relative_to(root).parts[:-1])]
    patches = [p for p in files if p.suffix in ('.patch', '.diff')]
    r['patches'] = [classify_patch(p) for p in patches]
    for kind in ('oot', 'dtb', 'module'):
        c = [x for x in r['patches'] if x['kind_by_content'] == kind or x['kind_by_name'] == kind]
        r[f'{kind}_patch'] = c[0]['path'] if len(c) == 1 else None
        if len(c) > 1:
            r['ambiguities'].append({'item': f'{kind} patch', 'candidates': [x['path'] for x in c]})
        if not c:
            r['notes'].append(f'No {kind} patch in package: stage SKIPPED (optional component absent)')
    # Driver sources shipped as a directory (not as a module patch)
    drv_dirs = sorted({f.parent for f in files if f.suffix == '.c'
                       and (f.parent / 'Makefile').is_file() and 'Application' not in f.relative_to(root).parts})
    r['driver_source_dirs'] = [str(d.relative_to(root)) for d in drv_dirs]
    r['components'] = {k: bool(r.get(f'{k}_patch')) for k in ('oot', 'dtb', 'module')}
    r['components']['driver_source_dir'] = bool(drv_dirs)
    if not (r['components']['module'] or drv_dirs):
        r['blockers'].append('No driver found (neither a module patch nor a driver source dir): nothing to port')
    for x in r['patches']:
        if x['kind_conflict']:
            r['ambiguities'].append({'item': 'patch kind', 'path': x['path'],
                                     'detail': f"name says {x['kind_by_name']}, content says {x['kind_by_content']}"})

    fw_dir = [p for p in under('firmware')]
    r['firmware_files'] = [{'path': str(p.relative_to(root)), 'sha256': sha256(p), 'bytes': p.stat().st_size,
                            'looks_like': 'ascii/intel-hex text' if p.read_bytes()[:1] in (b':', b'"') or p.read_bytes()[:200].isascii() else 'binary'}
                           for p in fw_dir]
    r['isp_files'] = [str(p.relative_to(root)) for p in files if p.suffix == '.isp']
    # ISP tuning integration rule: only *.isp directly inside the package's misc/ dir are deployment artifacts.
    # None there => optional component absent (not missing); .isp files elsewhere are never substituted.
    r['isp_tuning_misc'] = sorted(str(p.relative_to(root)) for p in files
                                  if p.parent == root / 'misc' and p.suffix.lower() == '.isp')
    r['libraries'] = [{'path': str(p.relative_to(root)), 'elf': elf_arch(p)} for p in files if '.so' in p.name and elf_arch(p)]
    r['scripts'] = [str(p.relative_to(root)) for p in files if p.suffix == '.sh']
    r['applications'] = [str(p.relative_to(root)) for p in under('application', 'applications')]
    r['nested_archives'] = [str(p.relative_to(root)) for p in files if re.search(r'\.(tar\.gz|tgz|tar\.bz2|tbz2|tar)$', p.name)]

    # Integrity -------------------------------------------------------------------------
    integ = []
    for f in files:
        if f.name.endswith('.md5') or 'integrity' in f.name.lower():
            covered = []
            for line in f.read_text(errors='replace').splitlines():
                mm = re.match(r'^([0-9a-f]{32})\s+\*?(.+)$', line.strip())
                if not mm:
                    continue
                target = (f.parent / mm[2]).resolve()
                actual = md5(target) if target.is_file() else None
                covered.append({'file': mm[2], 'expected': mm[1], 'actual': actual,
                                'status': 'OK' if actual == mm[1] else ('MISSING' if actual is None else 'MISMATCH')})
            integ.append({'manifest': str(f.relative_to(root)), 'entries': covered})
    r['integrity'] = integ
    covered_names = {e['file'] for i in integ for e in i['entries']}
    r['integrity_uncovered'] = [str(p.relative_to(root)) for p in files
                                if p.name not in covered_names and not p.name.endswith('.md5')]
    if any(e['status'] != 'OK' for i in integ for e in i['entries']):
        r['blockers'].append('Integrity manifest mismatch')

    # Nested release tarball ---------------------------------------------------------------
    inner = []
    for rel in r['nested_archives']:
        p = root / rel
        try:
            with tarfile.open(p) as tf:
                names = tf.getnames()
        except tarfile.TarError:
            continue
        im = INNER_RE.search(p.name)
        entry = {'path': rel, 'entries': len(names), 'identity_from_name': im.groupdict() if im else None,
                 'prebuilt_ko': [n for n in names if n.endswith('.ko')],
                 'prebuilt_dtbo': [n for n in names if n.endswith('.dtbo')],
                 'members_sample': names[:40]}
        inner.append(entry)
        if a.extract_inner and a.extract_to:
            d = Path(r.get('extracted_to', a.extract_to)) / 'inner' / Path(rel).name.split('.tar')[0]
            d.mkdir(parents=True, exist_ok=True)
            safe_extract(p, d)
            entry['extracted_to'] = str(d)
            entry['prebuilt_vermagic'] = {}
            for ko in sorted(d.rglob('*.ko')):
                out = subprocess.run(['modinfo', '-F', 'vermagic', str(ko)], capture_output=True, text=True).stdout.strip()
                entry['prebuilt_vermagic'][str(ko.relative_to(d))] = out
            entry['files'] = [{'path': str(x.relative_to(d)), 'sha256': sha256(x)} for x in sorted(d.rglob('*')) if x.is_file()]
    r['nested_release_archives'] = inner

    # Source-version evidence beyond names -------------------------------------------------
    evidence = []
    for s in r['scripts']:
        t = (root / s).read_text(errors='replace')
        for km in sorted(set(re.findall(r'/lib/modules/(\d+\.\d+\.\d+[\w.-]*)', t))):
            evidence.append({'file': s, 'kernel_release': km})
        for lm in sorted(set(re.findall(r'R(\d{2})\D{0,20}REVISION:?\s*([\d.]+)', t))):
            evidence.append({'file': s, 'l4t': f'{lm[0]}.{lm[1]}'})
    for e in inner:
        if e['identity_from_name']:
            evidence.append({'file': e['path'], 'l4t': e['identity_from_name']['l4t'], 'jetpack': e['identity_from_name']['jp']})
    for e in inner:
        for ko, vm in (e.get('prebuilt_vermagic') or {}).items():
            if vm:
                evidence.append({'file': f"{e['path']}:{ko}", 'kernel_release': vm.split(' ')[0], 'kind': 'prebuilt module vermagic'})
    r['source_version_evidence'] = evidence
    # Same basename in several places with different content -> ambiguity
    by_name = {}
    deliverable = re.compile(r'\.(bin|fw|isp|so(\.\d+)*|ko|dtbo|dtb|patch|diff|sh)$')
    inv_d = [x for x in inv if deliverable.search(x['path'])]
    for x in inv_d:
        by_name.setdefault(Path(x['path']).name, set()).add(x['sha256'])
    for e in inner:
        for x in e.get('files', []):
            if not deliverable.search(x['path']):
                continue
            by_name.setdefault(Path(x['path']).name, set()).add(x['sha256'])
    r['duplicate_names_differing_content'] = sorted(n for n, h in by_name.items() if len(h) > 1)
    for n in r['duplicate_names_differing_content']:
        r['ambiguities'].append({'item': 'same file name, different content', 'name': n})
    l4ts = {x['l4t'] for x in evidence if 'l4t' in x} | ({ident['l4t']} if 'l4t' in ident else set())
    r['source_l4t_candidates'] = sorted(l4ts)
    refmap = load_reference_map()
    r['source_release_mapping'] = {l: refmap['releases'].get(l) for l in sorted(l4ts)}
    if len(l4ts) > 1:
        r['ambiguities'].append({'item': 'source L4T', 'candidates': sorted(l4ts)})

    # Firmware expectations from driver/DT --------------------------------------------------
    fw_req, fw_cmp, fw_emb = set(), set(), set()
    dynamic = False
    for x in r['patches']:
        names, dyn, cmp_only, emb = fw_requests_from_patch(Path(x['path']).read_text(errors='replace'))
        fw_req |= set(names)
        fw_cmp |= set(cmp_only)
        fw_emb |= set(emb)
        dynamic |= dyn and x['kind_by_content'] == 'module'
    fw_cmp -= fw_req
    fw_req -= fw_emb
    r['firmware_expected'] = sorted(fw_req)
    # names only compared against (strcmp) -- e.g. other sensor variants' boot data; required only if the
    # migrated DT names them (fw_tool.py discover decides), never a blocker by themselves
    r['firmware_compared_only'] = sorted(fw_cmp)
    # compiled into a module (#include) or shipped as source by the patch: not /lib/firmware files
    r['firmware_embedded'] = sorted(fw_emb)
    if fw_cmp:
        r['notes'].append(f"Firmware names only compared in driver code (not required unless the DT names them; "
                          f"confirm with fw_tool.py discover): {sorted(fw_cmp)}")
    if fw_emb:
        r['notes'].append(f"Firmware compiled into modules / shipped as source by the patch (no /lib/firmware file): "
                          f"{sorted(fw_emb)}")
    r['firmware_name_is_dynamic'] = dynamic
    present = {Path(f['path']).name for f in r['firmware_files']}
    r['firmware_missing'] = sorted(n for n in fw_req if n.endswith('.bin') and n not in present)
    if r['firmware_missing']:
        r['blockers'].append(f"Firmware referenced but not in Firmware/: {r['firmware_missing']}")

    # Install scripts: static review only ---------------------------------------------------
    review = []
    risky = re.compile(r'\b(sudo|rm\s+-rf?|dd\s|mkfs|apt(-get)?\s|wget|curl|cp\s+[^\n]*/boot/|tar\s+-x[^\n]*-C\s+/|chown|chmod|config-by-hardware|reboot)\b')
    for s in r['scripts']:
        lines = (root / s).read_text(errors='replace').splitlines()
        review.append({'script': s, 'executed': False,
                       'risky_lines': [{'line': i + 1, 'text': l.strip()[:160]} for i, l in enumerate(lines) if risky.search(l)][:80]})
    r['script_review'] = review
    r['notes'].append('Package names give labels only. Source L4T must be confirmed from patch context (oot_patch.py) and kernel paths.')

    out = json.dumps(r, indent=2)
    if a.json:
        a.json.write_text(out + '\n')
    summary = {k: r[k] for k in ('package_root', 'identity_from_name', 'oot_patch', 'dtb_patch', 'module_patch',
                                  'firmware_files', 'firmware_expected', 'firmware_compared_only', 'firmware_embedded', 'firmware_missing', 'isp_files', 'isp_tuning_misc', 'libraries',
                                  'scripts', 'applications', 'source_l4t_candidates', 'source_release_mapping',
                                  'source_version_evidence', 'integrity', 'integrity_uncovered', 'components',
                                  'driver_source_dirs', 'script_review', 'notes', 'ambiguities', 'blockers')}
    summary['nested_release_archives'] = [{k: v for k, v in e.items() if k not in ('members_sample', 'files')} for e in inner]
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
