#!/usr/bin/env python3
"""Create and guard a porting staging workspace.

create   : make a run directory and copy Linux_for_Tegra (minus excluded heavy or
           root-owned parts) into it. Originals are only read.
protect  : record a marker for a read-only shared tree (e.g. the target kernel tree used as
           KERNEL_OUTPUT) so later writes can be detected.
check    : report files in protected trees modified after their marker.
relocate : record that a run dir and/or original BSP moved (old->new prefixes); later commands
           translate recorded paths. Evidence files are never rewritten.
rootfs-cmd: print (never run) the privileged commands that build the staged rootfs: copy, overlay
           merge, depmod, initramfs refresh, plus rollback. Use deploy_manifest.py to verify after.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import kernel_source_candidates, relocate_path  # noqa: E402

DEFAULT_EXCLUDES = [
    'rootfs',                 # root-owned; integrated via overlay + reviewed sudo command
    'source/*.tbz2', 'source/*.tbz2.sha1sum',
    'bootloader/system.img', 'bootloader/system.img.raw',   # flash images (~14 GB on R39); images are made
                                                            # by the flashing skill from the target BSP, never from staging
]
# + every kernel source dir found under source/kernel/ (name discovered, e.g. kernel-jammy-src,
#   kernel-noble): multi-GB, used read-only as KERNEL_HEADERS/KERNEL_OUTPUT and protected by marker.


def emit(obj):
    print(json.dumps(obj, indent=2))


def l4t_root(path):
    path = path.resolve()
    for cand in (path, path.parent, path.parent.parent):
        if (cand / 'nv_tegra' / 'nv_tegra_release').is_file() or (cand / 'flash.sh').is_file():
            if cand.name == 'Linux_for_Tegra':
                return cand
    raise ValueError(f'Cannot locate Linux_for_Tegra root from {path}')


def create(a):
    src = l4t_root(a.bsp)
    run = a.run.resolve()
    early = {'reports', 'evidence', 'logs'}            # stage 0-4 outputs written before staging
    if run.exists() and any(p.name not in early for p in run.iterdir()):
        raise ValueError(f'Run directory {run} holds more than stage 0-4 outputs (reports/ evidence/ logs/); choose a new run id')
    if src in run.parents or run == src:
        raise ValueError('Run directory must be outside the original BSP')
    _, kdirs = kernel_source_candidates(src / 'source')
    excludes = DEFAULT_EXCLUDES + [str(k.relative_to(src)) for k in kdirs if not a.copy_kernel] + list(a.exclude)
    dest = run / 'Linux_for_Tegra'
    cmd = ['rsync', '-a', '--info=stats1']
    for e in excludes:
        cmd += ['--exclude', '/' + e]
    cmd += [str(src) + '/', str(dest) + '/']
    meta = {'original_bsp': str(src), 'staging_bsp': str(dest), 'run': str(run),
            'created': time.strftime('%Y-%m-%dT%H:%M:%S'), 'excluded': excludes, 'rsync': cmd}
    if not a.execute:
        emit(dict(meta, status='plan-only'))
        return
    for sub in ('package', 'baseline', 'patches/oot', 'patches/dtb', 'patches/module',
                'logs', 'reports', 'evidence', 'rootfs-overlay'):
        (run / sub).mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    (run / 'logs' / 'stage-rsync.log').write_text(proc.stdout + proc.stderr)
    if proc.returncode != 0:
        emit(dict(meta, status='failed', returncode=proc.returncode, stderr=proc.stderr[-2000:]))
        sys.exit(1)
    (dest / '.porting-staging').write_text(json.dumps(meta, indent=2) + '\n')
    (run / '.porting-staging').write_text(json.dumps(meta, indent=2) + '\n')
    (run / 'run.json').write_text(json.dumps(meta, indent=2) + '\n')
    emit(dict(meta, status='created'))


def protect(a):
    tree = a.tree.resolve()
    run = a.run.resolve()
    if not tree.is_dir():
        raise ValueError(f'{tree} is not a directory')
    marker = run / 'evidence' / ('protect-' + tree.as_posix().strip('/').replace('/', '_') + '.json')
    stamp = time.time()
    # Count files and record the newest mtime: cheap and sufficient to detect writes later.
    newest, count = 0.0, 0
    for root, _, files in os.walk(tree):
        for f in files:
            try:
                m = os.lstat(os.path.join(root, f)).st_mtime
            except OSError:
                continue
            newest = max(newest, m)
            count += 1
    data = {'tree': str(tree), 'protected_at': stamp, 'file_count': count, 'newest_mtime': newest}
    marker.write_text(json.dumps(data, indent=2) + '\n')
    emit(dict(data, marker=str(marker)))


def check(a):
    run = a.run.resolve()
    results = []
    for marker in sorted((run / 'evidence').glob('protect-*.json')):
        data = json.loads(marker.read_text())
        tree, since = relocate_path(data['tree'], run), data['protected_at']
        changed, count = [], 0
        for root, _, files in os.walk(tree):
            for f in files:
                p = os.path.join(root, f)
                count += 1
                try:
                    if os.lstat(p).st_mtime > since:
                        changed.append(p)
                except OSError:
                    pass
        results.append({'tree': str(tree), 'recorded_as': data['tree'], 'files_before': data['file_count'], 'files_now': count,
                        'modified_after_protect': changed[:50], 'modified_count': len(changed),
                        'status': 'untouched' if not changed and count == data['file_count'] else 'MODIFIED'})
    emit({'protected_trees': results})
    if any(r['status'] != 'untouched' for r in results):
        sys.exit(1)


def relocate(a):
    run = a.run.resolve()
    f = run / 'relocation.json'
    data = json.loads(f.read_text()) if f.is_file() else {'prefixes': {}, 'log': []}
    for pair in a.map:
        old, new = pair.split('=', 1)
        if not Path(new).exists():
            raise ValueError(f'new path {new} does not exist')
        data['prefixes'][old.rstrip('/')] = new.rstrip('/')
        data['log'].append({'old': old, 'new': new, 'at': time.strftime('%Y-%m-%dT%H:%M:%S')})
    f.write_text(json.dumps(data, indent=2) + '\n')
    emit(data)


def rootfs_cmd(a):
    run = a.run.resolve()
    overlay = run / 'rootfs-overlay'
    meta = json.loads((run / 'run.json').read_text())
    staging = relocate_path(meta['staging_bsp'], run)
    original = relocate_path(meta['original_bsp'], run)
    target, original_rootfs = staging / 'rootfs', original / 'rootfs'
    files = sorted(str(p.relative_to(overlay)) for p in overlay.rglob('*') if p.is_file())
    kr = a.kernel_release
    mods_changed = any(f.startswith('lib/modules/') for f in files)
    steps = [
        {'id': 'copy-rootfs', 'why': 'staged rootfs = byte copy of the original (original only read)',
         'cmd': f'sudo rsync -aHAX --numeric-ids {original_rootfs}/ {target}/',
         'skip_if': f'{target}/etc/nv_tegra_release already exists and was verified'},
    ]
    # Per-file install: follows existing symlinked parents (merged-/usr rootfs: lib -> usr/lib). A directory
    # rsync without --keep-dirlinks would REPLACE such symlinks with real directories and break the rootfs.
    for f in files:
        steps.append({'id': 'install-file', 'why': 'verified ported artifact (see deploy manifest)',
                      'cmd': f'sudo install -D -o root -g root -m 0644 {overlay / f} {target / f}'})
    links = [str(p.relative_to(target)) for p in (target.iterdir() if target.is_dir() else []) if p.is_symlink()]
    if kr and mods_changed:
        steps.append({'id': 'depmod', 'why': 'modules.dep/alias for the new modules',
                      'cmd': f'sudo depmod -b {target} {kr}'})
    if mods_changed or a.force_initrd:
        tool = staging / 'tools' / 'l4t_update_initrd.sh'
        steps.append({'id': 'refresh-initrd', 'why': 'NVIDIA deploy contract: rebuild initramfs whenever rootfs/lib/modules changed '
                      '(module shadowing at early boot); writes bootloader/l4t_initrd.img and rootfs/boot/initrd',
                      'cmd': f'cd {staging} && sudo ./tools/l4t_update_initrd.sh',
                      'requires': [str(tool), 'qemu-aarch64 binfmt on the host (chroot)'], 'present': tool.is_file()})
    rollback = [f'# staged rootfs only; the original {original_rootfs} is never written',
                f'sudo rm -rf --one-file-system {target}   # discard staged rootfs entirely, then re-run copy-rootfs',
                '# or per-file: see deploy_manifest.py rollback (restores stock files it shadowed)']
    emit({'staged_rootfs_toplevel_symlinks': links, 'staged_rootfs': str(target), 'original_rootfs': str(original_rootfs), 'overlay': str(overlay),
          'overlay_files': files, 'steps': steps, 'commands': [s['cmd'] for s in steps], 'rollback': rollback,
          'verify_after': f'python3 scripts/deploy_manifest.py verify --run {run}',
          'note': 'Printed only. Review, then run each with ! <cmd>. Paths are absolute; nothing outside the run is written.'})


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest='cmd', required=True)
    c = s.add_parser('create')
    c.add_argument('--bsp', type=Path, required=True, help='Linux_for_Tegra or Linux_for_Tegra/source')
    c.add_argument('--run', type=Path, required=True, help='New run directory')
    c.add_argument('--exclude', action='append', default=[], help='Extra path under Linux_for_Tegra to skip')
    c.add_argument('--copy-kernel', action='store_true', help='also copy kernel source dirs (default: shared read-only + protected)')
    c.add_argument('--execute', action='store_true')
    c.set_defaults(fn=create)
    c = s.add_parser('protect')
    c.add_argument('--run', type=Path, required=True)
    c.add_argument('--tree', type=Path, required=True)
    c.set_defaults(fn=protect)
    c = s.add_parser('check')
    c.add_argument('--run', type=Path, required=True)
    c.set_defaults(fn=check)
    c = s.add_parser('relocate')
    c.add_argument('--run', type=Path, required=True)
    c.add_argument('--map', action='append', required=True, help='OLD=NEW absolute path prefix')
    c.set_defaults(fn=relocate)
    c = s.add_parser('rootfs-cmd')
    c.add_argument('--run', type=Path, required=True)
    c.add_argument('--kernel-release')
    c.add_argument('--force-initrd', action='store_true')
    c.set_defaults(fn=rootfs_cmd)
    a = p.parse_args()
    try:
        a.fn(a)
    except (ValueError, OSError) as e:
        p.exit(2, f'Error: {e}\n')


if __name__ == '__main__':
    main()
