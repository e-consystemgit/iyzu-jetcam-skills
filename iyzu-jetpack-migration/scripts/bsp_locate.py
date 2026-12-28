#!/usr/bin/env python3
"""Locate the target BSP (Linux_for_Tegra) and its rootfs from the Claude Code working directory.

Read-only. Nothing about a release, user or host path is assumed:
  1. --bsp given                      -> that tree only (Linux_for_Tegra, its parent, or its source/).
  2. otherwise search from --cwd (default: the real process working directory, resolved):
       <cwd> itself, <cwd>/Linux_for_Tegra, and Linux_for_Tegra dirs up to --depth levels below <cwd>.
     Staging copies made by this skill (marker .porting-staging) and trees inside a run directory are
     never candidates (an earlier run's BSP is not the target).
  3. each candidate is validated: source/ and rootfs/ exist, rootfs populated (etc/), canonical paths.
Exactly one valid candidate -> FOUND. Several -> AMBIGUOUS (ask the user, list them). None -> NOT-FOUND.

Also reports, from the target itself: kernel release(s) in rootfs lib/modules (cross-checked with
the kernel/Image banner), depmod search order, module/firmware/DTBO install locations, DTBO activation
mechanisms present, and the initrd refresh procedure the BSP ships.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import l4t_from_release_file, write_json  # noqa: E402

STAGING_MARKER = '.porting-staging'
SKIP_DIRS = {'.git', 'node_modules', '.cache', 'proc', 'sys', 'rootfs', 'source', 'bootloader', 'kernel'}


def resolve_in_root(root, rel):
    """Resolve rel inside root, following symlinks the way the TARGET would (absolute links rebased to
    root). Missing trailing components are appended unresolved. Never escapes root."""
    root = Path(os.path.realpath(root))
    cur = root
    parts = [p for p in Path(rel).parts if p not in ('/', '')]
    hops = 0
    while parts:
        p = parts.pop(0)
        if p == '.':
            continue
        if p == '..':
            cur = cur.parent if cur != root else root
            continue
        nxt = cur / p
        if nxt.is_symlink():
            hops += 1
            if hops > 40:
                raise OSError(f'symlink loop under {root} at {rel}')
            tgt = os.readlink(nxt)
            if tgt.startswith('/'):
                cur = root
            parts = [x for x in Path(tgt).parts if x not in ('/', '')] + parts
            continue
        cur = nxt
    cur = Path(os.path.normpath(cur))
    if cur != root and root not in cur.parents:
        raise OSError(f'{rel} resolves outside {root}')
    return cur


def is_l4t(d):
    return (d / 'rootfs').is_dir() or (d / 'source').is_dir() or (d / 'flash.sh').is_file()


def in_staging_run(d):
    for p in [d, *d.parents]:
        if (p / STAGING_MARKER).exists() or ((p / 'run.json').is_file() and (p / 'rootfs-overlay').exists()):
            return True
    return False


def candidates(cwd, depth):
    cwd = Path(os.path.realpath(cwd))
    found = []
    if cwd.name == 'Linux_for_Tegra' or (is_l4t(cwd) and (cwd / 'rootfs').is_dir()):
        found.append(cwd)
    if cwd.name in ('source', 'rootfs') and cwd.parent.name == 'Linux_for_Tegra':
        found.append(cwd.parent)
    base_depth = len(cwd.parts)
    for root, dirs, _ in os.walk(cwd):
        r = Path(root)
        lvl = len(r.parts) - base_depth
        if r.name == 'Linux_for_Tegra' and r != cwd:
            found.append(r)
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if lvl < depth and d not in SKIP_DIRS and not (r / d).is_symlink()]
    out, seen = [], set()
    for c in found:
        c = Path(os.path.realpath(c))
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def image_release(image):
    if not image.is_file():
        return None
    with open(image, 'rb') as f:
        data = f.read(64 << 20)
    m = re.search(rb'Linux version (\S+)', data)
    return m[1].decode(errors='replace') if m else None


def depmod_search(rootfs):
    order = []
    for d in ('etc/depmod.d', 'usr/lib/depmod.d', 'lib/depmod.d'):
        p = resolve_in_root(rootfs, d)
        if p.is_dir():
            for f in sorted(p.glob('*.conf')):
                for line in f.read_text(errors='replace').splitlines():
                    if line.strip().startswith('search '):
                        order += [x for x in line.split()[1:] if x not in order]
    return order or ['built-in']  # kmod default when no config


def inspect(l4t):
    l4t = Path(os.path.realpath(l4t))
    rootfs = l4t / 'rootfs'
    r = {'l4t': str(l4t), 'source': str(l4t / 'source'), 'rootfs': str(rootfs), 'problems': [], 'warnings': []}
    if not (l4t / 'source').is_dir():
        r['problems'].append('Linux_for_Tegra/source/ missing')
    if not rootfs.is_dir():
        r['problems'].append('Linux_for_Tegra/rootfs/ missing')
        return r
    if not (rootfs / 'etc').is_dir():
        r['problems'].append('rootfs/ is not populated (no etc/)')
        return r
    r['rootfs_owner_uid'] = rootfs.stat().st_uid
    r['rootfs_writable_by_user'] = os.access(rootfs, os.W_OK) and os.access(resolve_in_root(rootfs, 'lib'), os.W_OK)
    r['top_level_symlinks'] = {p.name: os.readlink(p) for p in rootfs.iterdir() if p.is_symlink()}
    r['l4t_release'] = l4t_from_release_file(rootfs / 'etc/nv_tegra_release') or l4t_from_release_file(l4t / 'nv_tegra/nv_tegra_release')
    r['apply_binaries_marker'] = (rootfs / 'etc/nv_tegra_release').is_file()
    if not r['apply_binaries_marker']:
        r['warnings'].append('rootfs/etc/nv_tegra_release missing: apply_binaries.sh not run')
    mods = resolve_in_root(rootfs, 'lib/modules')
    krels = sorted(p.name for p in mods.iterdir() if p.is_dir() and ((p / 'kernel').is_dir() or (p / 'modules.dep').is_file())) if mods.is_dir() else []
    img = image_release(l4t / 'kernel/Image')
    rimg = image_release(resolve_in_root(rootfs, 'boot/Image'))
    r['kernel_releases_in_rootfs'] = krels
    r['kernel_image_release'] = img
    r['rootfs_boot_image_release'] = rimg
    pick = [k for k in krels if k in (img, rimg)] or (krels if len(krels) == 1 else [])
    r['kernel_release'] = pick[0] if len(pick) == 1 else None
    if not krels:
        r['problems'].append('no lib/modules/<release> in rootfs')
    elif r['kernel_release'] is None:
        r['problems'].append(f'kernel release ambiguous: rootfs {krels}, kernel/Image {img}, rootfs/boot/Image {rimg}')
    elif img and img != r['kernel_release']:
        r['warnings'].append(f'kernel/Image release {img} != rootfs modules {r["kernel_release"]}')
    kr = r['kernel_release']
    if kr:
        mdir = mods / kr
        order = depmod_search(rootfs)
        r['depmod_search_order'] = order
        # Where stock out-of-tree modules live: first search dir (not built-in) that holds .ko files.
        oot = None
        for s in order:
            if s != 'built-in' and (mdir / s).is_dir() and next((mdir / s).rglob('*.ko*'), None):
                oot = s
                break
        r['oot_module_dir'] = f'lib/modules/{kr}/{oot}' if oot else None
        if not oot:
            r['warnings'].append('no stock out-of-tree module dir found in the depmod search path; '
                                 'new modules need an explicit destination')
        sm = [p for p in (resolve_in_root(rootfs, f'boot/System.map-{kr}'), l4t / 'kernel/System.map') if p.is_file()]
        r['system_map'] = str(sm[0]) if sm else None
    r['firmware_dir'] = 'lib/firmware' if resolve_in_root(rootfs, 'lib/firmware').is_dir() else None
    boot = resolve_in_root(rootfs, 'boot')
    act = []
    if resolve_in_root(rootfs, 'opt/nvidia/jetson-io').is_dir():
        act.append('jetson-io (scans /boot/*.dtbo on the target)')
    if (boot / 'extlinux/extlinux.conf').is_file():
        act.append('extlinux OVERLAYS (/boot/<x>.dtbo)')
    if (l4t / 'kernel/dtb').is_dir():
        act.append('flash-conf OVERLAY_DTB_FILE (Linux_for_Tegra/kernel/dtb/)')
    r['dtbo_rootfs_dir'] = 'boot' if boot.is_dir() else None
    r['dtbo_l4t_dir'] = 'kernel/dtb' if (l4t / 'kernel/dtb').is_dir() else None
    r['dtbo_activation_mechanisms'] = act
    tool = l4t / 'tools/l4t_update_initrd.sh'
    r['initrd'] = {'procedure': 'tools/l4t_update_initrd.sh' if tool.is_file() else None,
                   'tool': str(tool) if tool.is_file() else None,
                   'outputs': [p for p in ('bootloader/l4t_initrd.img', 'rootfs/boot/initrd') if (l4t / p).is_file()],
                   'needs': ['root (chroot)', 'qemu-aarch64-static on the host or in nv_tegra/'],
                   'note': None if tool.is_file() else 'BSP ships no tools/l4t_update_initrd.sh: discover this '
                   "release's documented initramfs procedure; never borrow another release's tool"}
    r['staging_copy'] = (l4t / STAGING_MARKER).exists()
    return r


def locate(cwd=None, bsp=None, depth=3):
    cwd = Path(os.path.realpath(cwd or os.getcwd()))
    out = {'cwd': str(cwd), 'explicit_bsp': str(bsp) if bsp else None}
    if bsp:
        b = Path(os.path.realpath(bsp))
        if b.name in ('source', 'rootfs'):
            b = b.parent
        if not b.name == 'Linux_for_Tegra' and (b / 'Linux_for_Tegra').is_dir():
            b = b / 'Linux_for_Tegra'
        cands = [b]
    else:
        cands = candidates(cwd, depth)
    rejected, valid = [], []
    for c in cands:
        if not bsp and in_staging_run(c):
            rejected.append({'path': str(c), 'reason': 'staging copy / earlier run (not a target BSP)'})
            continue
        info = inspect(c)
        (rejected if info['problems'] else valid).append(info if not info['problems'] else
                                                          {'path': str(c), 'reason': '; '.join(info['problems']), 'info': info})
    out['candidates_rejected'] = rejected
    if len(valid) == 1:
        out['status'], out['bsp'] = 'FOUND', valid[0]
    elif len(valid) > 1:
        out['status'] = 'AMBIGUOUS'
        out['valid_candidates'] = [v['l4t'] for v in valid]
        out['ask'] = 'Several target BSPs found; ask the user which Linux_for_Tegra is the target (or pass --bsp).'
    else:
        out['status'] = 'NOT-FOUND'
        out['ask'] = (f'No usable Linux_for_Tegra (with source/ and a populated rootfs/) under {cwd}. Ask the user to '
                      'start Claude Code in the directory containing the target Linux_for_Tegra, or to give its path (--bsp).')
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--cwd', type=Path, help='default: the actual working directory')
    ap.add_argument('--bsp', type=Path, help='explicit Linux_for_Tegra (user-supplied)')
    ap.add_argument('--depth', type=int, default=3)
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()
    out = locate(a.cwd, a.bsp, a.depth)
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2))
    sys.exit({'FOUND': 0, 'AMBIGUOUS': 3, 'NOT-FOUND': 2}[out['status']])


if __name__ == '__main__':
    main()
