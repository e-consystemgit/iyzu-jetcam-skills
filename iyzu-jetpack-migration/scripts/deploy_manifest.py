#!/usr/bin/env python3
"""Deployment manifest for a porting run: what goes into the staged BSP, where, with which checksum,
what stock file it replaces or shadows, and how to roll it back. Read-only except --json/--md output.

build    : walk <run>/rootfs-overlay (+ non-rootfs deploy files such as kernel/dtb/*.dtbo in the
           staged Linux_for_Tegra that differ from the original BSP) and write reports/deploy_manifest.json
verify   : after the user ran the printed privileged commands, check the staged rootfs against the
           manifest (checksums, modules.dep, initrd refresh, Image mirror, stock files kept)
rollback : print per-file rollback commands for the STAGED BSP (the original is never written)

Paths are discovered from <run>/run.json (+ relocation.json). Nothing here runs sudo.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import elf_arch, relocate_path, sha256, write_json  # noqa: E402


def run_paths(run):
    meta = json.loads((run / 'run.json').read_text())
    return relocate_path(meta['staging_bsp'], run), relocate_path(meta['original_bsp'], run)


def kind_of(rel):
    n = rel.lower()
    if n.startswith('lib/modules/') and n.endswith(('.ko', '.ko.xz', '.ko.zst')):
        return 'kernel-module'
    if n.startswith('lib/firmware/'):
        return 'firmware'
    if n.endswith('.dtbo') or n.endswith('.dtb'):
        return 'device-tree'
    if '.so' in Path(n).name:
        return 'shared-library'
    if 'camera_overrides' in n or n.endswith('.isp'):
        return 'isp-tuning'
    if n.startswith(('usr/bin/', 'usr/local/bin/', 'usr/sbin/')):
        return 'application'
    return 'other'


def safe_sha(p):
    try:
        return sha256(p) if p.is_file() else None
    except PermissionError:
        return 'unreadable'


def module_shadows(orig_rootfs, rel):
    """Other copies of the same module name under lib/modules/<krel>/ in the ORIGINAL rootfs."""
    parts = Path(rel).parts
    if len(parts) < 4:
        return []
    mdir = orig_rootfs / parts[0] / parts[1] / parts[2]
    name = Path(rel).name
    out = []
    if mdir.is_dir():
        for p in mdir.rglob(name):
            r = str(p.relative_to(orig_rootfs))
            if r != rel:
                out.append(r)
    return out


def build(a):
    run = a.run.resolve()
    staging, original = run_paths(run)
    overlay = run / 'rootfs-overlay'
    orig_rootfs = original / 'rootfs'
    entries = []
    for p in sorted(overlay.rglob('*')):
        if not p.is_file():
            continue
        rel = str(p.relative_to(overlay))
        stock = orig_rootfs / rel
        stock_sha = safe_sha(stock)
        new_sha = sha256(p)
        e = {'source': str(p), 'dest': f'rootfs/{rel}', 'kind': kind_of(rel), 'sha256': new_sha,
             'size': p.stat().st_size, 'elf_arch': elf_arch(p),
             'stock_status': ('new' if stock_sha is None else 'identical-to-stock' if stock_sha == new_sha else 'replaces-stock'),
             'stock_sha256': stock_sha}
        if e['kind'] == 'kernel-module':
            e['shadows'] = module_shadows(orig_rootfs, rel)
        entries.append(e)
    # Non-rootfs deploy files: compare selected staged dirs with the original BSP (new or changed files only)
    other = []
    for sub in a.l4t_dir:
        sd, od = staging / sub, original / sub
        if not sd.is_dir():
            continue
        for p in sorted(sd.rglob('*')):
            if not p.is_file():
                continue
            rel = str(p.relative_to(staging))
            o = original / rel
            if o.is_file() and o.stat().st_size == p.stat().st_size and sha256(o) == sha256(p):
                continue
            other.append({'source': str(p), 'dest': rel, 'kind': kind_of(rel), 'sha256': sha256(p),
                          'stock_status': 'replaces-stock' if o.is_file() else 'new',
                          'stock_sha256': safe_sha(o)})
    excluded = []
    for x in a.excluded:
        item, _, reason = x.partition('=')
        excluded.append({'item': item, 'status': 'BLOCKED/not deployed', 'reason': reason})
    m = {'run': str(run), 'generated': time.strftime('%Y-%m-%dT%H:%M:%S'), 'staging_bsp': str(staging),
         'original_bsp': str(original), 'kernel_release': a.kernel_release,
         'rootfs_entries': entries, 'l4t_entries': other, 'excluded_components': excluded,
         'summary': {
             'rootfs_files': len(entries),
             'replaces_stock': [e['dest'] for e in entries + other if e['stock_status'] == 'replaces-stock'],
             'module_shadowing': {e['dest']: e['shadows'] for e in entries if e.get('shadows')},
             'modules_changed': any(e['kind'] == 'kernel-module' for e in entries),
         },
         'policy': 'Stock NVIDIA files are replaced only when the port changed their source; every replacement is '
                   'listed above with the stock checksum so it can be restored from the original BSP.'}
    out = a.json or run / 'reports' / 'deploy_manifest.json'
    write_json(out, m)
    print(json.dumps(m['summary'], indent=2))
    print(f'manifest: {out}')


def verify(a):
    run = a.run.resolve()
    mf = a.manifest or run / 'reports' / 'deploy_manifest.json'
    m = json.loads(Path(mf).read_text())
    staging, original = run_paths(run)
    rootfs = staging / 'rootfs'
    checks = []

    def chk(name, ok, detail=''):
        checks.append({'check': name, 'ok': bool(ok), 'detail': str(detail)})

    chk('staged rootfs exists', (rootfs / 'etc').is_dir(), rootfs)
    chk('staged rootfs has apply_binaries marker', (rootfs / 'etc/nv_tegra_release').is_file())
    for e in m['rootfs_entries'] + m['l4t_entries']:
        p = staging / e['dest']
        chk(f"{e['dest']} checksum", safe_sha(p) == e['sha256'], 'missing' if not p.exists() else '')
    kr = m.get('kernel_release')
    if m['summary']['modules_changed'] and kr:
        dep = rootfs / 'lib/modules' / kr / 'modules.dep'
        txt = dep.read_text(errors='replace') if dep.is_file() else ''
        for e in m['rootfs_entries']:
            if e['kind'] == 'kernel-module':
                rel = e['dest'].split(f'lib/modules/{kr}/', 1)[-1]
                chk(f'modules.dep lists {rel}', f'{rel}:' in txt)
        merged = max((os.lstat(staging / e['dest']).st_mtime for e in m['rootfs_entries'] if (staging / e['dest']).exists()), default=0)
        for f in ('bootloader/l4t_initrd.img', 'rootfs/boot/initrd'):
            p = staging / f
            chk(f'{f} refreshed after module merge', p.is_file() and p.stat().st_mtime >= merged,
                'run tools/l4t_update_initrd.sh (NVIDIA deploy contract)')
    ki, ri = staging / 'kernel/Image', rootfs / 'boot/Image'
    if ki.is_file() and ri.is_file():
        chk('kernel/Image == rootfs/boot/Image', ki.stat().st_size == ri.stat().st_size and sha256(ki) == sha256(ri))
    if a.deep:
        # every original rootfs file not in the manifest must be unchanged (size + mtime; root-only files skipped)
        orig = original / 'rootfs'

        def physical(rel):  # manifest paths are logical (lib/...); os.walk sees physical paths (usr/lib/... on merged-/usr)
            return os.path.relpath(os.path.realpath(orig / rel), os.path.realpath(orig))
        listed = {physical(e['dest'][len('rootfs/'):]) for e in m['rootfs_entries']}
        regen = (physical('boot/initrd'), physical(f'lib/modules/{kr}') + '/modules.')
        diff, skipped = [], 0
        for root, dirs, files in os.walk(orig):
            for f in files:
                o = Path(root) / f
                rel = str(o.relative_to(orig))
                if rel in listed or rel.startswith(regen):
                    continue
                try:
                    so, ss = os.lstat(o), os.lstat(rootfs / rel)
                except PermissionError:
                    skipped += 1
                    continue
                except FileNotFoundError:
                    diff.append(rel + ' (missing)')
                    continue
                if so.st_size != ss.st_size or int(so.st_mtime) != int(ss.st_mtime):
                    diff.append(rel)
        chk('unrelated stock rootfs files unchanged', not diff, f'{len(diff)} differ, {skipped} unreadable: {diff[:20]}')
    ok = all(c['ok'] for c in checks)
    res = {'manifest': str(mf), 'checks': checks, 'status': 'PASS' if ok else 'FAIL'}
    write_json(run / 'reports' / 'deploy_verify.json', res)
    for c in checks:
        print(('PASS ' if c['ok'] else 'FAIL ') + c['check'] + (f"  [{c['detail']}]" if c['detail'] and not c['ok'] else ''))
    print('deploy verify:', res['status'])
    sys.exit(0 if ok else 1)


def rollback(a):
    run = a.run.resolve()
    m = json.loads(((a.manifest or run / 'reports' / 'deploy_manifest.json')).read_text())
    staging, original = run_paths(run)
    lines = [f'# Rollback of the STAGED BSP {staging}. The original {original} is never written.']
    for e in m['rootfs_entries'] + m['l4t_entries']:
        dst = staging / e['dest']
        if e['stock_status'] == 'new':
            lines.append(f'sudo rm -f {dst}')
        elif e['stock_status'] == 'replaces-stock':
            lines.append(f'sudo cp -a {original / e["dest"]} {dst}')
    if m['summary']['modules_changed'] and m.get('kernel_release'):
        lines.append(f'sudo depmod -b {staging / "rootfs"} {m["kernel_release"]}')
        lines.append(f'cd {staging} && sudo ./tools/l4t_update_initrd.sh')
    lines.append(f'# full reset: sudo rm -rf --one-file-system {staging / "rootfs"} and re-run stage.py rootfs-cmd step copy-rootfs')
    print('\n'.join(lines))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest='cmd', required=True)
    b = s.add_parser('build')
    b.add_argument('--run', type=Path, required=True)
    b.add_argument('--kernel-release', required=True)
    b.add_argument('--l4t-dir', action='append', default=['kernel/dtb'], help='Staged Linux_for_Tegra subdir to diff against the original (default kernel/dtb)')
    b.add_argument('--excluded', action='append', default=[], help='"<component>=<reason>" not deployed (e.g. blocked library)')
    b.add_argument('--json', type=Path)
    b.set_defaults(fn=build)
    v = s.add_parser('verify')
    v.add_argument('--run', type=Path, required=True)
    v.add_argument('--manifest', type=Path)
    v.add_argument('--deep', action='store_true', help='also compare every unrelated stock rootfs file (slow)')
    v.set_defaults(fn=verify)
    r = s.add_parser('rollback')
    r.add_argument('--run', type=Path, required=True)
    r.add_argument('--manifest', type=Path)
    r.set_defaults(fn=rollback)
    a = p.parse_args()
    try:
        a.fn(a)
    except (ValueError, OSError, KeyError) as e:
        p.exit(2, f'Error: {e}\n')


if __name__ == '__main__':
    main()
