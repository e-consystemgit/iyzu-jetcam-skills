#!/usr/bin/env python3
"""Dependency discovery for iyzu-jetpack-migration (read-only; re-run every session, never cached).

Classes:
  core        package discovery, patch analysis, driver/OOT/DT migration (python3, PyYAML, patch, diff tools)
  build       optional build/verify stages (cross toolchain, make, readelf/nm/objcopy, dtc/fdtoverlay, modinfo)
  deploy      staged rootfs integration (rsync, install, depmod, qemu-aarch64 for the initramfs refresh)
  flash       image generation + flashing: EXTERNAL flashing skill (default NVIDIA jetson-flash-image)
  hw          hardware validation tools (run on the kit; listed, not checked on the host)
  skills      bundled driver helper (scripts/porting.py + references/driver-reference-map.yaml)

The flashing skill is discovered in: ~/.claude/skills, <cwd>/.claude/skills, <workspace>/.claude/skills,
--skill-dir dirs, and plugin skill dirs under ~/.claude/plugins. Its SKILL.md is read, every
referenced local file is resolved, and its stated chip families / flow tools are matched against the
target (--chip-family, --boot-dev). Missing skill => flash stages BLOCKED-DEPENDENCY with the standard
notice; every other stage stays usable. --flash-skill selects an alternative skill the user named:
it is inspected the same way and reported as user-selected (must be reviewed before use).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import toolchain_candidates, workspace_root, write_json  # noqa: E402

DEFAULT_FLASH_SKILL = 'jetson-flash-image'
NOTICE = ('Required dependency not found: NVIDIA jetson-flash-image.\n\n'
          'The camera package migration and rootfs integration can continue, but image generation/flashing '
          'requires an appropriate Jetson flashing skill.\n\n'
          'Please install or make the NVIDIA jetson-flash-image skill available to Claude Code, then ask me to continue.\n\n'
          'Official source: https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills\n'
          'Install the complete bundle: git clone https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills.git && cd jetson-bsp-skills && '
          './setup.sh --workspace <workspace>')


def skill_roots(extra, ws):
    roots = [Path.home() / '.claude/skills', Path.cwd() / '.claude/skills', ws / '.claude/skills'] + list(extra)
    plug = Path.home() / '.claude/plugins'
    if plug.is_dir():
        roots += sorted({p.parent.parent for p in plug.glob('**/skills/*/SKILL.md')})
    out = []
    for r in roots:
        if r.is_dir() and r.resolve() not in [o.resolve() for o in out]:
            out.append(r)
    return out


def frontmatter_name(skill_md):
    m = re.search(r'^---\s*\n(.*?)\n---', skill_md.read_text(errors='replace'), re.S)
    n = m and re.search(r'^name:\s*["\']?([\w.-]+)', m[1], re.M)
    return n[1] if n else skill_md.parent.name


def find_skills(roots):
    found = {}
    for r in roots:
        for md in sorted(r.glob('*/SKILL.md')):
            found.setdefault(frontmatter_name(md), []).append(md)
    return found


INCOMPLETE_NOTICE = ('The NVIDIA jetson-flash-image skill was found at {path} but it is incomplete: missing {missing}.\n\n'
                     'Image generation/flashing through it is paused (it is not used partially). Options: install the complete '
                     'skill bundle (see install_hint) and ask me to continue, or flash manually with your existing NVIDIA '
                     'flashing setup from the integrated Linux_for_Tegra. The compiled artifact ZIP is delivered either way.')


def inspect_flash_skill(md, chip, boot_dev):
    text = md.read_text(errors='replace')
    refs = set(re.findall(r'\]\(([^)#\s]+\.(?:md|ya?ml|sh|py))(?:#[^)]*)?\)', text))
    refs |= set(re.findall(r'`((?:\.\./)*(?:scripts|references|tools|context)/[\w./-]+\.(?:md|ya?ml|sh|py))`', text))
    refs = sorted(refs)
    resolved = {r: (md.parent / r).resolve().is_file() for r in refs if not r.startswith('http')}
    fams = sorted(set(f.lower() for f in re.findall(r'\b(T\d{3})\b', text)))
    tools = sorted(set(re.findall(r'\b(flash\.sh|l4t_initrd_flash\.sh)\b', text)))
    media = sorted(set(m.lower() for m in re.findall(r'\b(eMMC|SD|NVMe|USB|UFS)\b', text)))
    r = {'path': str(md), 'name': frontmatter_name(md), 'referenced_files': resolved,
         'missing_referenced_files': [k for k, v in resolved.items() if not v],
         'chip_families_documented': fams, 'flow_tools_documented': tools, 'boot_media_documented': media,
         'has_rcm_gate': bool(re.search(r'RCM|recovery', text, re.I)),
         'has_user_confirmation_gate': bool(re.search(r'explicit(ly)? (confirm|acceptance)', text, re.I)),
         'supports_image_only': bool(re.search(r'--no-flash|image[- ]only|without flashing|offline image generation', text, re.I))}
    r['complete'] = not r['missing_referenced_files']
    issues = []
    if chip and chip.lower() not in fams:
        issues.append(f'target chip family {chip} not documented by this skill')
    if boot_dev:
        kind = 'nvme' if boot_dev.startswith('nvme') else 'usb' if boot_dev.startswith('sd') else \
            'emmc' if boot_dev.startswith('mmcblk0') else 'sd' if boot_dev.startswith('mmcblk') else None
        if kind and kind not in media:
            issues.append(f'boot medium {kind} not documented by this skill')
    if r['missing_referenced_files']:
        issues.append('referenced files missing (skill installed without its shared context?): '
                      + ', '.join(r['missing_referenced_files']))
    if not (r['has_rcm_gate'] and r['has_user_confirmation_gate']):
        issues.append('no recovery-mode / explicit confirmation gate found in its instructions')
    r['issues'] = issues
    r['supports_target'] = not any(i.startswith(('target chip', 'boot medium', 'no recovery')) for i in issues)
    return r


BUNDLE_PRUNE = {'Linux_for_Tegra', 'rootfs', 'node_modules', '.git', '.cache', 'proc', 'sys', 'staging', 'bsps',
                'x-tools', 'toolchain', 'Source', 'source', 'Image', '.local', 'snap'}


def find_bundles(name, search=None, depth=6):
    """Local copies of a skill BUNDLE: <root>/setup.sh + <root>/skills/<name>/SKILL.md (the bundle's documented
    installer copies skills/ + context/ + references/ into <workspace>/.claude). search: dirs to scan
    (default: $ECON_FLASH_BUNDLE_SEARCH (os.pathsep list) or the home directory), pruned, depth-limited."""
    if search is None:
        env = os.environ.get('ECON_FLASH_BUNDLE_SEARCH')
        search = [Path(x) for x in env.split(os.pathsep)] if env else [Path.home()]
    out, seen = [], set()
    for top in search:
        top = Path(top)
        if not top.is_dir():
            continue
        for dp, dns, fns in os.walk(top):
            d = Path(dp)
            lvl = len(d.relative_to(top).parts)
            dns[:] = [x for x in dns if x not in BUNDLE_PRUNE and not (x.startswith('.') and x != '.claude')] \
                if lvl < depth else []
            if 'setup.sh' in fns and (d / 'skills' / name / 'SKILL.md').is_file() and d.resolve() not in seen:
                seen.add(d.resolve())
                usage = (d / 'setup.sh').read_text(errors='replace')
                r = inspect_flash_skill(d / 'skills' / name / 'SKILL.md', None, None)
                out.append({'path': str(d), 'skill': str(d / 'skills' / name / 'SKILL.md'), 'complete': r['complete'],
                            'missing_referenced_files': r['missing_referenced_files'],
                            'setup_documents_workspace': '--workspace' in usage,
                            'setup_installs_into': '<workspace>/.claude' if '.claude' in usage else None})
    return out


def install_offer(name, ws, search=None):
    """Offer (never performed here) to install a complete local bundle with its own documented setup procedure."""
    b = [x for x in find_bundles(name, search) if x['complete'] and x['setup_documents_workspace']]
    if not b:
        return None
    target = Path(ws) / '.claude'
    return {'bundle': b[0]['path'], 'other_bundles': [x['path'] for x in b[1:]], 'workspace': str(ws),
            'installs_into': str(target), 'target_exists': target.exists(),
            'procedure': f"bash {b[0]['path']}/setup.sh --workspace {ws}",
            'requires': "the user's explicit authorization (deliver.py install-flash-skill --authorized --by ...); "
                        'refused if the target .claude already exists (nothing is ever overwritten; --force never used)'}


def flash_skill_status(name, roots, chip=None, boot_dev=None, ws=None, bundle_search=None):
    """Shared by deps.py and flash_plan.py. AVAILABLE (complete + supports the target) | INCOMPLETE (found, supports
    the target, referenced files/scripts missing: not used) | BLOCKED-UNSUPPORTED | BLOCKED-DEPENDENCY (not found)."""
    cands = [inspect_flash_skill(md, chip, boot_dev) for md in find_skills(roots).get(name, [])]
    out = {'skill': name, 'user_selected_alternative': name != DEFAULT_FLASH_SKILL,
           'search_roots': [str(r) for r in roots], 'candidates': cands}
    usable = [c for c in cands if c['supports_target']]
    complete = [c for c in usable if c['complete']]
    if not cands:
        out['status'] = 'BLOCKED-DEPENDENCY'
        out['notice'] = NOTICE if name == DEFAULT_FLASH_SKILL else \
            f'Selected flashing skill "{name}" was not found in: ' + ', '.join(out['search_roots'])
        out['install_hint'] = install_hint()
        if ws is not None:
            out['install_offer'] = install_offer(name, ws, bundle_search)
    elif not usable:
        out['status'] = 'BLOCKED-UNSUPPORTED'
    elif complete:
        out['status'], out['use'] = 'AVAILABLE', complete[0]['path']
        out['supports_image_only'] = complete[0]['supports_image_only']
    else:
        out['status'] = 'INCOMPLETE'
        out['notice'] = INCOMPLETE_NOTICE.format(path=usable[0]['path'], missing=', '.join(usable[0]['missing_referenced_files']))
        out['install_hint'] = install_hint()
        if ws is not None:
            out['install_offer'] = install_offer(name, ws, bundle_search)
    out['manual_flash_option'] = ('You can flash the integrated Linux_for_Tegra yourself with your existing NVIDIA setup '
                                  '(flash.sh / l4t_initrd_flash.sh per the NVIDIA developer guide for your board).')
    return out


def tool(name):
    return shutil.which(name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--workspace', type=Path)
    ap.add_argument('--skill-dir', action='append', default=[], type=Path, help='Extra dir holding <skill>/SKILL.md')
    ap.add_argument('--flash-skill', default=DEFAULT_FLASH_SKILL, help='Flashing skill name (alternative only if the user chose it)')
    ap.add_argument('--chip-family', help='e.g. t234 (from flash_plan.py / board conf CHIPID)')
    ap.add_argument('--boot-dev', help='e.g. nvme0n1p1')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()
    ws = workspace_root(a.workspace)
    roots = skill_roots(a.skill_dir, ws)
    skills = find_skills(roots)

    def entry(name, ok, detail=''):
        return {'name': name, 'ok': bool(ok), 'detail': detail}

    py = sys.version.split()[0]
    try:
        import yaml  # noqa: F401
        has_yaml = True
    except ImportError:
        has_yaml = False
    core = [entry('python3', True, py), entry('PyYAML', has_yaml), entry('patch', tool('patch')),
            entry('diff', tool('diff')), entry('tar', tool('tar'))]
    tcs = toolchain_candidates(ws, ws / 'bsps', *(p for p in (ws / 'bsps').glob('*') if p.is_dir()))
    build = [entry('cross toolchain (aarch64 gcc)', tcs, tcs[0] if tcs else 'none found (bsp_init --toolchain)'),
             entry('make', tool('make')), entry('readelf', tool('readelf')),
             entry('cross objcopy/nm', tcs and Path(tcs[0] + 'objcopy').exists(), 'needed by modversions/verify_modules'),
             entry('modinfo', tool('modinfo')), entry('dtc', tool('dtc'), 'or BSP kernel scripts/dtc'),
             entry('fdtoverlay', tool('fdtoverlay'), 'or Linux_for_Tegra/kernel/fdtoverlay'),
             entry('c++filt', tool('c++filt'), 'symbol demangling in userspace_abi')]
    qemu = tool('qemu-aarch64-static') or Path('/usr/bin/qemu-aarch64-static').exists()
    deploy = [entry('rsync', tool('rsync')), entry('install', tool('install')), entry('depmod', tool('depmod') or Path('/sbin/depmod').exists()),
              entry('qemu-aarch64-static', qemu, 'chroot for tools/l4t_update_initrd.sh'),
              entry('modprobe (discoverability check)', tool('modprobe') or Path('/sbin/modprobe').exists()),
              entry('sudo', tool('sudo'), 'rootfs_install.py runs one privileged worker after user authorization'),
              entry('password prompt route', askpass_route(), 'sudo -A desktop dialog / terminal; else one user-run command')]
    here = Path(__file__).resolve().parent
    helper = [here / 'porting.py', here.parent / 'references/driver-reference-map.yaml']
    skill_deps = [entry('driver helper (bundled porting.py + driver-reference-map.yaml)', all(p.is_file() for p in helper),
                        str(helper[0]) if all(p.is_file() for p in helper) else 'skill install incomplete: reinstall the release')]

    flash = flash_skill_status(a.flash_skill, roots, a.chip_family, a.boot_dev, ws=ws)
    flash['lsusb'] = entry('lsusb (RCM detection)', tool('lsusb'))
    hw = ['on the kit: v4l2-ctl, media-ctl, i2cdetect, gst-launch-1.0 + nvarguscamerasrc (Argus), dmesg, modinfo']

    groups = {'core': core, 'build': build, 'deploy': deploy, 'skills': skill_deps}
    out = {'workspace': str(ws), 'core_ok': all(e['ok'] for e in core),
           'groups': groups, 'flash': flash, 'hw_validation': hw,
           'stage_impact': {
               'discovery/driver/OOT/DT migration': 'OK' if all(e['ok'] for e in core) else 'BLOCKED',
               'module/DTBO builds': 'OK' if all(e['ok'] for e in build[:4]) else 'BLOCKED (see build group)',
               'rootfs integration': 'OK' if all(e['ok'] for e in deploy[:-1]) else 'BLOCKED (see deploy group)',
               'image generation + flashing': flash['status'],
               'hardware validation': 'needs the flashed kit'}}
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2, default=str))
    if flash.get('notice'):
        print('\n' + flash['notice'], file=sys.stderr)
    sys.exit(0 if out['core_ok'] else 1)


def askpass_route():
    import os
    if os.environ.get('SUDO_ASKPASS'):
        return 'SUDO_ASKPASS=' + os.environ['SUDO_ASKPASS']
    if (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and any(tool(t) for t in ('zenity', 'kdialog', 'ssh-askpass')):
        return 'desktop dialog via scripts/askpass.sh'
    return 'terminal' if sys.stdin.isatty() else ''


def install_hint():
    """Only sources evidenced on this host (a local clone's git remote / setup.sh); never invented."""
    hints = []
    import os
    skip = {'.claude', '.cache', '.local', 'econ-porting-workspace', 'Linux_for_Tegra', 'node_modules', '.git', 'snap'}
    base = Path.home()
    for root, dirs, files in os.walk(base):
        depth = len(Path(root).relative_to(base).parts)
        dirs[:] = [d for d in dirs if d not in skip and depth < 9]
        if Path(root).name == 'jetson-flash-image' and 'SKILL.md' in files and Path(root).parent.name == 'skills':
            repo = Path(root).parent.parent
            remote = subprocess.run(['git', '-C', str(repo), 'remote', 'get-url', 'origin'], capture_output=True, text=True).stdout.strip()
            hints.append({'local_clone': str(repo), 'git_remote': remote or None,
                          'install': f'{repo}/setup.sh --workspace <workspace>' if (repo / 'setup.sh').is_file() else None,
                          'note': "setup.sh copies skills/ + context/ into <workspace>/.claude/ (per that repo's README); "
                                  'start Claude Code from <workspace> or pass --skill-dir <workspace>/.claude/skills'})
    return hints or [{'note': 'No local copy found. Give the user the official source (https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills, '
                              './setup.sh --workspace <workspace>); never download it for them or use another URL.'}]


if __name__ == '__main__':
    main()
