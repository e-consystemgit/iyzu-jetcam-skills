#!/usr/bin/env python3
"""Base BSP initialization gate (read-only). Release-agnostic: everything is discovered.

Given <BSP>/Linux_for_Tegra/source (or Linux_for_Tegra), discover and cross-check:
L4T release (release files, never directory names), kernel source/version/release, kernel
build output, kernel config, NVIDIA OOT tree and build state, DT overlay dirs per SoC,
toolchain, rootfs + module/firmware install dirs, board confs and flash tooling.

Result: status PASS / FAIL plus `capabilities` telling which later stages this BSP can serve:
  analysis  - OOT/DT/driver analysis against target sources
  build     - module/DTBO builds (needs built kernel output + toolchain)
  deploy    - rootfs integration (needs rootfs with apply_binaries done)
  flash     - flash tooling + board confs present
A source-only BSP (e.g. only public sources) is valid for analysis; builds/deploy are BLOCKED.
Exit status 0 = PASS (analysis possible), 1 = FAIL. Writes only --json/--md.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (find_l4t_root, kernel_makefile_version, kernel_output_candidates,  # noqa: E402
                    kernel_source_candidates, l4t_from_release_file, load_reference_map,
                    toolchain_candidates, workspace_root)


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def image_banner(path):
    """'Linux version ...' line from an uncompressed arm64 Image (None if absent/compressed)."""
    if not path or not Path(path).is_file():
        return None
    data = Path(path).read_bytes()
    i = data.find(b'Linux version ')
    if i < 0:
        return None
    return data[i:data.find(b'\n', i)].decode(errors='replace').strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('bsp', type=Path, help='<BSP>/Linux_for_Tegra/source or Linux_for_Tegra')
    ap.add_argument('--kernel-src', type=Path, help='Override kernel source dir (default: kernel_src_build_env.sh, else the only candidate)')
    ap.add_argument('--kernel-out', type=Path, help='Override kernel build output (O=) dir (default: searched)')
    ap.add_argument('--toolchain', help='CROSS_COMPILE prefix (default: searched next to the BSP, workspace, ~)')
    ap.add_argument('--soc', help='SoC dir under source/hardware/nvidia (e.g. t23x); needed only if several exist')
    ap.add_argument('--assume-l4t', help='User-supplied L4T release when no release file exists (recorded as user-supplied)')
    ap.add_argument('--workspace', type=Path, help='Workspace root (default $ECON_PORTING_WORKSPACE or ~/econ-porting-workspace)')
    ap.add_argument('--staging', help='Staging BSP path to show in the report')
    ap.add_argument('--json', type=Path)
    ap.add_argument('--md', type=Path)
    a = ap.parse_args()

    l4t = find_l4t_root(a.bsp)
    src = l4t / 'source'
    r = {'bsp_root': str(l4t.parent), 'l4t_root': str(l4t), 'source': str(src), 'checks': [],
         'blockers': [], 'warnings': [], 'ambiguities': [], 'evidence': {}}

    def check(name, ok, detail, mandatory=True):
        r['checks'].append({'check': name, 'ok': bool(ok), 'detail': str(detail), 'mandatory': mandatory})
        if not ok:
            (r['blockers'] if mandatory else r['warnings']).append(f'{name}: {detail}')

    # 1. L4T release: release files only (directory/tarball names are labels, not evidence)
    rel_sources = {}
    for f in (l4t / 'nv_tegra' / 'nv_tegra_release', l4t / 'rootfs' / 'etc' / 'nv_tegra_release'):
        v = l4t_from_release_file(f)
        if v:
            rel_sources[str(f)] = v
    vals = sorted(set(rel_sources.values()))
    r['evidence']['l4t_release_files'] = rel_sources
    if len(vals) > 1:
        r['ambiguities'].append(f'release files disagree: {rel_sources}')
    l4t_rel = vals[0] if len(vals) == 1 else None
    r['target_l4t_source'] = 'release-file' if l4t_rel else None
    if not l4t_rel and a.assume_l4t:
        l4t_rel, r['target_l4t_source'] = a.assume_l4t, 'user-supplied (unverified)'
    r['target_l4t'] = l4t_rel
    if not l4t_rel:
        r['ambiguities'].append('no nv_tegra_release found: L4T release unknown; ask the user (--assume-l4t) and treat as unverified')

    refmap = load_reference_map()
    rel_entry = (refmap.get('releases') or {}).get(l4t_rel or '', {})
    r['target_jetpack'] = rel_entry.get('jetpack')
    r['reference_map_entry'] = rel_entry or None
    if l4t_rel and not rel_entry:
        r['warnings'].append(f'L4T {l4t_rel} not in reference-map.yaml: NEW release, follow "New release" in references/03-oot-migration.md')

    # 2. Kernel source (directory name discovered, never assumed)
    named, cands = kernel_source_candidates(src)
    ksrc = a.kernel_src or (src / 'kernel' / named if named else None)
    if ksrc is None:
        if len(cands) == 1:
            ksrc = cands[0]
        elif len(cands) > 1:
            r['ambiguities'].append(f'several kernel source dirs {[c.name for c in cands]}; pass --kernel-src')
    r['kernel_source'] = str(ksrc) if ksrc else None
    r['kernel_source_candidates'] = [str(c) for c in cands]
    check('kernel source', ksrc and (Path(ksrc) / 'Makefile').is_file(), ksrc)
    kver = kernel_makefile_version(Path(ksrc) / 'Makefile') if ksrc else None
    r['kernel_version'] = kver
    exp = rel_entry.get('kernel')
    if kver and exp:
        check('kernel version vs reference map (evidence only)', str(kver).startswith(str(exp)), f'{kver} vs map {exp}', mandatory=False)

    # 3. Kernel build output
    kouts = [Path(a.kernel_out)] if a.kernel_out else (kernel_output_candidates(src, Path(ksrc)) if ksrc else [])
    if len(kouts) > 1:
        r['ambiguities'].append(f'several kernel build outputs {list(map(str, kouts))}; using the first, pass --kernel-out')
    kout = kouts[0] if kouts else None
    krel_file = kout / 'include/config/kernel.release' if kout else None
    krel = krel_file.read_text().strip() if krel_file and krel_file.is_file() else None
    r['kernel_output'], r['kernel_release'] = (str(kout) if kout else None), krel
    built = bool(kout and (kout / '.config').is_file() and krel and (kout / 'Module.symvers').is_file())
    check('kernel built (.config, kernel.release, Module.symvers)', built, kout or 'no build output found', mandatory=False)
    if kout and (kout / '.config').is_file():
        cfg = (kout / '.config').read_text(errors='replace')
        r['kernel_config'] = {k: (re.search(rf'^{k}=(.*)$', cfg, re.M) or [None, 'n'])[1]
                              for k in ('CONFIG_LOCALVERSION', 'CONFIG_MODVERSIONS', 'CONFIG_MODULE_SIG',
                                        'CONFIG_MODULE_SIG_FORCE', 'CONFIG_MODULE_SIG_ALL', 'CONFIG_ARM64',
                                        'CONFIG_ARCH_TEGRA', 'CONFIG_VIDEO_V4L2', 'CONFIG_MEDIA_CONTROLLER')}
    built_img = kout / 'arch/arm64/boot/Image' if kout else None
    r['built_image_banner'] = image_banner(built_img)
    stock_img = l4t / 'kernel' / 'Image'
    r['l4t_kernel_image_banner'] = image_banner(stock_img)
    if krel and r['l4t_kernel_image_banner']:
        check('kernel.release matches Linux_for_Tegra/kernel/Image', f'Linux version {krel} ' in r['l4t_kernel_image_banner'] + ' ',
              f'{krel} vs {r["l4t_kernel_image_banner"][:70]}')
    if built_img and built_img.is_file() and stock_img.is_file():
        same = built_img.stat().st_size == stock_img.stat().st_size and built_img.read_bytes() == stock_img.read_bytes()
        r['built_image_installed_in_l4t'] = same
        if not same:
            r['warnings'].append('Linux_for_Tegra/kernel/Image differs from the locally built Image: modules built against the '
                                 'local kernel need identical CRCs (check with modversions.py) and the flashed Image decided explicitly')

    # 4. rootfs, apply_binaries, install dirs
    rootfs = l4t / 'rootfs'
    r['rootfs'] = {'present': (rootfs / 'etc').is_dir(),
                   'apply_binaries_done': (rootfs / 'etc' / 'nv_tegra_release').is_file(),
                   'owner_uid': rootfs.stat().st_uid if rootfs.exists() else None}
    mods = rootfs / 'lib' / 'modules'
    r['rootfs_module_dirs'] = sorted(p.name for p in mods.iterdir()) if mods.is_dir() else []
    if krel and r['rootfs']['present']:
        check('rootfs /lib/modules/<kernel.release>', krel in r['rootfs_module_dirs'], r['rootfs_module_dirs'], mandatory=False)
    if krel and (mods / krel).is_dir():
        # where does this release install NVIDIA OOT modules? (discovered, e.g. updates/ vs extra/)
        loc = {}
        for ko in (mods / krel).rglob('*.ko*'):
            top = ko.relative_to(mods / krel).parts[0]
            loc[top] = loc.get(top, 0) + 1
        r['rootfs_module_layout'] = loc
    r['rootfs_firmware_dir'] = str(rootfs / 'lib/firmware') if (rootfs / 'lib/firmware').is_dir() else None

    # 5. NVIDIA OOT
    oot = src / 'nvidia-oot'
    check('nvidia-oot source', (oot / 'Makefile').is_file(), oot)
    kos = list(oot.rglob('*.ko')) if oot.is_dir() else []
    r['nvidia_oot'] = {'path': str(oot), 'built_ko_count': len(kos), 'module_symvers': (oot / 'Module.symvers').is_file()}
    if kos:
        vm = run(['modinfo', '-F', 'vermagic', str(kos[0])]).strip()
        r['nvidia_oot']['sample_vermagic'] = vm
        if krel:
            check('nvidia-oot vermagic matches kernel.release', vm.split(' ')[0] == krel, f'{vm} vs {krel}', mandatory=False)
    conft = sorted(src.glob('out/*conftest*')) + sorted(src.glob('*/nvidia-conftest'))
    r['conftest'] = str(conft[0]) if conft else None
    check('NVIDIA conftest output', conft, 'generated by the OOT build (make modules)', mandatory=False)
    mk = (src / 'Makefile').read_text(errors='replace') if (src / 'Makefile').is_file() else ''
    r['source_makefile_targets'] = sorted(set(re.findall(r'^([A-Za-z][\w-]*)\s*:', mk, re.M)))
    r['source_makefile_has_sensor_driver'] = 'sensor-driver' in r['source_makefile_targets']
    r['build_hints'] = {'nvbuild_sh': (src / 'nvbuild.sh').is_file(),
                        'kernel_src_build_env': (src / 'kernel_src_build_env.sh').is_file(),
                        'makefile_forwards_goals': 'MAKECMDGOALS' in mk}

    # 6. DT overlays per SoC dir (selected by --soc, single candidate, or left ambiguous)
    ovls = {p.parent.parent.name: p for p in sorted(src.glob('hardware/nvidia/*/nv-public/overlay'))}
    r['dt_overlay_dirs_all'] = {k: str(v) for k, v in ovls.items()}
    soc_dirs = {k: v for k, v in ovls.items() if re.match(r't\d', k)}
    ovl = None
    if a.soc:
        ovl = ovls.get(a.soc)
    elif len(soc_dirs) == 1:
        ovl = next(iter(soc_dirs.values()))
    elif soc_dirs:
        r['ambiguities'].append(f'several SoC overlay dirs {sorted(soc_dirs)}: pick from the package DT patch paths (--soc)')
    r['dt_overlay_dir'] = str(ovl) if ovl else None
    check('NVIDIA nv-public overlay dir', ovls, 'source/hardware/nvidia/<soc>/nv-public/overlay')
    dts_build = src / 'build' / 'nvidia-public' / 'devicetree'
    r['dt_build_scripts'] = str(dts_build) if dts_build.is_dir() else None
    r['kernel_dtb_dir'] = str(l4t / 'kernel' / 'dtb') if (l4t / 'kernel' / 'dtb').is_dir() else None
    r['base_dtb_count'] = len(list((l4t / 'kernel' / 'dtb').glob('*.dtb'))) if r['kernel_dtb_dir'] else 0

    # 7. Toolchain
    ws = workspace_root(a.workspace)
    tcs = [a.toolchain] if a.toolchain else toolchain_candidates(l4t.parent, ws)
    tc = tcs[0] if tcs else None
    r['cross_compile_candidates'] = tcs
    gcc = Path(tc + 'gcc') if tc else None
    gccv = run([str(gcc), '--version']).splitlines()[:1] if gcc and gcc.exists() else []
    r['cross_compile'], r['toolchain_version'] = tc, (gccv[0] if gccv else None)
    check('cross toolchain', gccv, gcc or 'none found', mandatory=False)
    banner = r['built_image_banner'] or r['l4t_kernel_image_banner'] or ''
    if gccv and banner:
        ver = re.search(r'(\d+\.\d+\.\d+)\s*$', gccv[0])
        r['toolchain_matches_kernel_banner'] = bool(ver and ver[1] in banner)
        if not r['toolchain_matches_kernel_banner']:
            r['warnings'].append(f'Toolchain {gccv[0]} differs from the compiler in the kernel banner: {banner[:160]}')

    # 8. Flash infrastructure (discovered; flashing itself belongs to the NVIDIA flash skill)
    confs = sorted(p.name for p in l4t.glob('*.conf'))
    tools = {t: (l4t / t).exists() for t in ('flash.sh', 'tools/kernel_flash/l4t_initrd_flash.sh', 'nvautoflash.sh',
                                             'tools/l4t_update_initrd.sh', 'tools/l4t_create_default_user.sh',
                                             'tools/board_automation/boardctl', 'apply_binaries.sh')}
    r['flash_infra'] = {'board_conf_count': len(confs), 'tools': tools,
                        'initrd': {'bootloader/l4t_initrd.img': (l4t / 'bootloader/l4t_initrd.img').is_file(),
                                   'rootfs/boot/initrd': (rootfs / 'boot/initrd').is_file()}}

    # 9. Capabilities and status
    caps = {
        'analysis': bool(oot.is_dir() and ksrc),
        'build': bool(built and gccv and (oot / 'Makefile').is_file()),
        'deploy': bool(r['rootfs']['present'] and r['rootfs']['apply_binaries_done'] and krel),
        'flash': bool(confs and tools['flash.sh']),
    }
    r['capabilities'] = caps
    for k, why in (('build', 'needs built kernel output (.config, kernel.release, Module.symvers) and a toolchain'),
                   ('deploy', 'needs rootfs with apply_binaries done and a kernel.release'),
                   ('flash', 'needs board .conf files and flash.sh')):
        if not caps[k]:
            r['warnings'].append(f'capability {k} BLOCKED: {why}')
    r['staging_bsp'] = a.staging
    r['status'] = 'PASS' if not r['blockers'] and caps['analysis'] else 'FAIL'

    md = ['BASE BSP INITIALIZATION', '',
          f"- BSP root: {r['bsp_root']}",
          f"- Linux_for_Tegra source: {r['source']}",
          f"- Target L4T: {r['target_l4t']} ({r['target_l4t_source'] or 'unknown'})",
          f"- Target JetPack: {r['target_jetpack'] or 'not in reference-map.yaml (label only, never authoritative)'}",
          f"- Target kernel: {r['kernel_version']} (release {r['kernel_release']})",
          f"- Kernel source: {r['kernel_source']}",
          f"- Kernel output: {r['kernel_output']}",
          f"- Kernel config: {r.get('kernel_config')}",
          f"- NVIDIA OOT source: {r['nvidia_oot']['path']} (built .ko: {r['nvidia_oot']['built_ko_count']})",
          f"- DT overlay dir: {r['dt_overlay_dir']} (all: {list(r['dt_overlay_dirs_all'])})",
          f"- Toolchain: {r['cross_compile']} ({r['toolchain_version']})",
          f"- Rootfs: {r['rootfs']}; module layout: {r.get('rootfs_module_layout')}",
          f"- Flash infra: {r['flash_infra']['board_conf_count']} confs; tools {r['flash_infra']['tools']}",
          f"- Capabilities: {caps}",
          f"- Staging BSP: {r['staging_bsp'] or 'not yet created'}",
          f"- BSP validation status: {r['status']}", '']
    for title, key in (('Blockers', 'blockers'), ('Ambiguities (ask the user only for these)', 'ambiguities'), ('Warnings', 'warnings')):
        if r[key]:
            md += [f'{title}:'] + [f'- {x}' for x in r[key]] + ['']
    text = '\n'.join(md)
    if a.json:
        a.json.write_text(json.dumps(r, indent=2, default=str) + '\n')
    if a.md:
        a.md.write_text(text + '\n')
    print(text)
    sys.exit(0 if r['status'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
