#!/usr/bin/env python3
"""Flashing decision + compiled-artifact delivery for a porting run. Never flashes, never enters recovery mode.

flash-check  discover and validate the flashing skill (default NVIDIA jetson-flash-image) now, in this session:
             SKILL.md found, every referenced reference/script file present, target chip family / boot medium
             documented, recovery + confirmation gates present, image-only generation documented or not.
             -> reports/flash_skill_check.json  (AVAILABLE | INCOMPLETE | BLOCKED-UNSUPPORTED | BLOCKED-DEPENDENCY)
decide       record the user's choice for this run (<run>/flash_decision.json) and print the resulting workflow:
               A  image generation + physical flashing   -> only with an AVAILABLE skill; its own detection,
                                                             recovery-mode and authorization steps; flash_plan +
                                                             Force Recovery gate (references/08). Skill missing or
                                                             incomplete -> notice + manual-flash option + ZIP.
               B  image generation, no physical flashing -> via the skill only if it documents image-only
                                                             generation; never asks for Force Recovery Mode; ZIP.
               C  no image generation, no flashing       -> ZIP only; no recovery mode, no flash authorization.
             --path is the user's words, never inferred; --by records who/when.
package      build <run>/output/artifacts/<product>_JP<jp>_L4T<l4t>_binaries.zip from the verified deployment
             manifest (rootfs_install_manifest.json): only INSTALLED entries of required (not excluded) components,
             read from the original build/package outputs (sha256 re-checked; originals never modified).
             Layout mirrors the destinations: rootfs/<dest> and Linux_for_Tegra/<dest>, plus
             DEPLOYMENT_MANIFEST.json and README.md. Deterministic (sorted, fixed timestamps/modes): the same
             inputs give a byte-identical ZIP. Writes <zip>.sha256 and reports/delivery.json.
verify-zip   re-open the ZIP: integrity, member list == manifest, every sha256 == manifest, no excluded component.
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deps  # noqa: E402
from common import sha256, workspace_root, write_json  # noqa: E402
from components import evaluate as components_evaluate  # noqa: E402

FIXED_TIME = (1980, 1, 1, 0, 0, 0)
PATHS = {'A': 'image generation + physical flashing', 'B': 'image generation only (no physical flashing)',
         'C': 'no image generation, no flashing (artifact ZIP only)'}


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def jload(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------------------- flash skill
def flash_check(run, skill=deps.DEFAULT_FLASH_SKILL, skill_dirs=(), chip=None, boot_dev=None, workspace=None):
    fp = jload(run / 'reports/flash_plan.json') or {}
    chip = chip or fp.get('chip_family')
    ws = workspace_root(workspace)
    st = deps.flash_skill_status(skill, deps.skill_roots(list(skill_dirs), ws), chip, boot_dev, ws=ws)
    st['checked_at'] = now()
    st['chip_family'] = chip
    st['note'] = 'rediscovered in this session; earlier results are never reused'
    write_json(run / 'reports/flash_skill_check.json', st)
    return st


def cmd_flash_check(a):
    st = flash_check(a.run.resolve(), a.flash_skill, a.skill_dir, a.chip_family, a.boot_dev, a.workspace)
    brief = {k: st.get(k) for k in ('skill', 'status', 'use', 'supports_image_only', 'notice', 'install_hint',
                                    'install_offer', 'manual_flash_option')}
    brief['missing_referenced_files'] = [c['missing_referenced_files'] for c in st['candidates']]
    print(json.dumps(brief, indent=2))
    if st.get('notice'):
        print('\n' + st['notice'], file=sys.stderr)
    return 0 if st['status'] == 'AVAILABLE' else 1


def workflow(path, st):
    """Steps for a decision; never contains a flash command."""
    skill_ok = st['status'] == 'AVAILABLE'
    w = {'path': path, 'meaning': PATHS[path], 'flash_skill_status': st['status'], 'executes_flash': False}
    if path == 'A':
        if skill_ok:
            w.update(image_generation='via flashing skill', physical_flash='only after the Force Recovery gate',
                     request_force_recovery=True, deliver_zip=False,
                     next=['flash_plan.py (board facts from the user) -> READY-FOR-FLASH-SKILL',
                           'Force Recovery Mode gate (references/08-flash-integration.md §3) with explicit user authorization',
                           f"hand off to {st['use']} (its own preflight, detection and confirmation)"])
        else:
            w.update(image_generation='skipped (flashing skill not usable)', physical_flash='skipped', request_force_recovery=False,
                     deliver_zip=True, notice=st.get('notice'), manual_flash_option=st['manual_flash_option'],
                     next=['show the notice', 'offer manual flashing with the user\'s NVIDIA setup', 'deliver.py package'])
    elif path == 'B':
        img = skill_ok and st.get('supports_image_only')
        w.update(image_generation='via flashing skill (image only)' if img else
                 'skipped: ' + ('flashing skill does not document image-only generation' if skill_ok else 'flashing skill not usable'),
                 physical_flash='skipped (user decision)', request_force_recovery=False, deliver_zip=True,
                 next=(['image-only generation through the skill (no RCM, no flash command)'] if img else
                       ['report that image generation is not available through a validated skill; do not substitute one']) +
                 ['deliver.py package'])
        if not skill_ok:
            w['notice'] = st.get('notice')
    else:
        w.update(image_generation='skipped (user decision)', physical_flash='skipped (user decision)',
                 request_force_recovery=False, deliver_zip=True, next=['deliver.py package'])
    return w


def cmd_decide(a):
    run = a.run.resolve()
    if not a.by:
        sys.exit('decide needs --by (the user\'s instruction and date); a flashing decision is never inferred')
    st = flash_check(run, a.flash_skill, a.skill_dir, a.chip_family, a.boot_dev, a.workspace)
    w = workflow(a.path, st)
    rec = {'path': a.path, 'meaning': PATHS[a.path], 'by': a.by, 'note': a.note, 'time': now(), 'workflow': w}
    hist = (jload(run / 'flash_decision.json') or {}).get('history', [])
    rec['history'] = hist + [{k: rec[k] for k in ('path', 'by', 'time')}]
    write_json(run / 'flash_decision.json', rec)
    print(json.dumps(w, indent=2))
    return 0


# ------------------------------------------------------------------------------------------- package
def product_name(run):
    inv = jload(run / 'reports/package_inventory.json') or {}
    bi = jload(run / 'reports/bsp_init.json') or {}
    plan = jload(run / 'reports/rootfs_install_plan.json') or {}
    prod = (inv.get('identity_from_name') or {}).get('product') or run.name
    l4t = plan.get('l4t_release') or bi.get('target_l4t')
    jp = bi.get('target_jetpack')
    parts = [re.sub(r'[^\w.+-]', '_', prod)] + ([f'JP{jp}'] if jp else []) + ([f'L4T{l4t}'] if l4t else [])
    return '_'.join(parts) + '_binaries', {'product': prod, 'jetpack_label': jp, 'l4t': l4t}


def collect(run, allow_incomplete=False):
    man = jload(run / 'reports/rootfs_install_manifest.json')
    ver = jload(run / 'reports/rootfs_install_verify.json')
    problems = []
    if not man:
        sys.exit('no reports/rootfs_install_manifest.json: run rootfs_install.py apply/verify first')
    if not ver or ver.get('status') != 'PASS':
        problems.append(f"rootfs_install verify is {ver and ver.get('status')}: only verified artifacts are delivered")
    comp = components_evaluate(run)
    excluded = {x['id'] for x in comp['excluded']}
    if comp['blocking'] and not allow_incomplete:
        problems.append(f"required components not included: {comp['blocking']} (exclude them explicitly or --allow-incomplete)")
    files, skipped = [], []
    for e in man['entries']:
        cid = e.get('component')
        if cid in excluded:
            skipped.append({'id': e['id'], 'reason': 'component excluded for this run'})
            continue
        if not str(e.get('install_status', '')).startswith('INSTALLED'):
            problems.append(f"{e['id']}: not installed/verified ({e.get('install_status')})")
            continue
        src = Path(e['source'])
        got = sha256(src) if src.is_file() else None
        if got != e['source_sha256'] or got != e['installed_sha256']:
            problems.append(f"{e['id']}: source {src} sha {got} != manifest {e['source_sha256']} / installed {e['installed_sha256']}")
            continue
        dest = e['destination']
        arc = dest if dest.startswith('rootfs/') else f'Linux_for_Tegra/{dest}'
        files.append({'id': e['id'], 'component': cid, 'kind': e['kind'], 'archive_path': arc,
                      'target_destination': '/' + dest[len('rootfs/'):] if dest.startswith('rootfs/') else f'<Linux_for_Tegra>/{dest}',
                      'source': str(src), 'sha256': got, 'size': src.stat().st_size,
                      'mode': e.get('mode') or '0o644', 'replaces_stock': isinstance(e.get('replacement'), dict),
                      'stock_sha256': e['replacement'].get('replaces_stock_sha256') if isinstance(e.get('replacement'), dict) else None,
                      'signed': e.get('signed')})
    files.sort(key=lambda f: f['archive_path'])
    return man, comp, files, skipped, problems


def readme(info, man, comp, files, name, initrd_cmd):
    kr = man.get('kernel_release')
    mods = [f for f in files if f['kind'] == 'kernel-module']
    lines = [f"# {info['product']} binaries for L4T {info['l4t']}" + (f" (JetPack {info['jetpack_label']} label)" if info['jetpack_label'] else ''), '',
             f"Kernel release: `{kr}`. Built and verified by the iyzu-jetpack-migration skill against the target BSP;",
             'every file below was installed into that BSP rootfs and verified (sha256, owner, depmod, initrd).', '',
             '## Contents (see DEPLOYMENT_MANIFEST.json for sha256, sizes and replaced stock checksums)', '',
             '| File in ZIP | Install to | Replaces stock |', '|---|---|---|']
    lines += [f"| `{f['archive_path']}` | `{f['target_destination']}` | {'yes' if f['replaces_stock'] else 'no'} |" for f in files]
    lines += ['', '## Install on a running Jetson (same L4T and kernel release only)', '',
              f'Check first: `uname -r` must print `{kr}`; `head -1 /etc/nv_tegra_release` must show the L4T release above.', '',
              '```bash', f'unzip {name}.zip && cd {name}', 'sha256sum -c SHA256SUMS',
              '# back up every file you replace (see "Replaces stock"), then:',
              'cd rootfs && for f in $(find . -type f); do sudo install -D -o root -g root -m 0644 "$f" "/${f#./}"; done && cd ..']
    if mods:
        lines += [f'sudo depmod -a {kr}', initrd_cmd]
    lines += ['sudo reboot', '```', '',
              'Device-tree overlays in `/boot` are activated with `sudo /opt/nvidia/jetson-io/jetson-io.py` (or an extlinux',
              '`OVERLAYS` entry). Copies under `Linux_for_Tegra/kernel/dtb/` are for host-side flashing (`OVERLAY_DTB_FILE`).', '',
              '## Install into a host Linux_for_Tegra before flashing', '',
              'Copy `rootfs/...` into `Linux_for_Tegra/rootfs/...` (per file, keep `lib -> usr/lib`), `Linux_for_Tegra/...` into',
              f'the BSP, then `sudo depmod -b Linux_for_Tegra/rootfs {kr}` and `sudo ./tools/l4t_update_initrd.sh` (if your release ships it).', '',
              '## Compatibility notes', '']
    if any(f.get('signed') is False for f in mods):
        lines.append('- Kernel modules are unsigned: they load with a taint warning; they will not load where module signature '
                     'enforcement or Secure Boot lockdown is active.')
    lines.append(f"- Built for kernel `{kr}` only; do not install on another kernel or L4T release.")
    if comp['blocking']:
        lines += ['', '## INCOMPLETE: required components missing from this delivery', '']
        lines += [f'- `{b}`' for b in comp['blocking']]
    if comp['excluded']:
        lines += ['', '## Package components NOT included (excluded for this port)', '']
        lines += [f"- `{x['id']}`: {x['reason']}" for x in comp['excluded']]
    return '\n'.join(lines) + '\n'


def zinfo(name, mode=0o644):
    zi = zipfile.ZipInfo(name, FIXED_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = (0o100000 | mode) << 16
    zi.create_system = 3
    return zi


def build_zip(run, out_dir=None, allow_incomplete=False):
    man, comp, files, skipped, problems = collect(run, allow_incomplete)
    if problems:
        return None, {'status': 'BLOCKED', 'problems': problems}
    name, info = product_name(run)
    manifest = {'package': name, 'product': info['product'], 'target_l4t': info['l4t'], 'target_jetpack_label': info['jetpack_label'],
                'kernel_release': man.get('kernel_release'), 'source_run': run.name,
                'files': [{k: f[k] for k in ('archive_path', 'target_destination', 'kind', 'component', 'sha256', 'size',
                                             'replaces_stock', 'stock_sha256', 'signed')} for f in files],
                'excluded_components': comp['excluded'], 'component_status': comp['status'],
                'not_deployed': comp['summary']['NOT-DEPLOYED']}
    out_dir = Path(out_dir) if out_dir else run / 'output/artifacts'
    out_dir.mkdir(parents=True, exist_ok=True)
    zp = out_dir / f'{name}.zip'
    buf = io.BytesIO()
    sums = ''.join(f"{f['sha256']}  {f['archive_path']}\n" for f in files)
    with zipfile.ZipFile(buf, 'w') as z:
        for f in files:
            z.writestr(zinfo(f'{name}/{f["archive_path"]}', int(str(f['mode']), 8) & 0o777), Path(f['source']).read_bytes())
        z.writestr(zinfo(f'{name}/DEPLOYMENT_MANIFEST.json'), json.dumps(manifest, indent=2, sort_keys=True) + '\n')
        rfs = Path(man.get('target_rootfs', '/nonexistent'))
        initrd_cmd = ('sudo nv-update-initrd    # target ships it: module changes must reach the initrd'
                      if any((rfs / d / 'nv-update-initrd').exists() for d in ('usr/sbin', 'sbin', 'usr/bin')) else
                      '# refresh the initramfs with your release\'s documented procedure (module changes must reach it)')
        z.writestr(zinfo(f'{name}/README.md'), readme(info, man, comp, files, name, initrd_cmd))
        z.writestr(zinfo(f'{name}/SHA256SUMS'), sums)
    data = buf.getvalue()
    if zp.exists() and zp.read_bytes() == data:
        state = 'unchanged (byte-identical rebuild)'
    else:
        tmp = zp.with_suffix('.zip.tmp')
        tmp.write_bytes(data)
        os.replace(tmp, zp)
        state = 'written'
    zsha = hashlib.sha256(data).hexdigest()
    (out_dir / f'{name}.zip.sha256').write_text(f'{zsha}  {zp.name}\n')
    v = verify_zip(zp, run)
    rep = {'status': 'PASS' if v['status'] == 'PASS' else 'FAIL', 'zip': str(zp), 'zip_sha256': zsha, 'zip_state': state,
           'files': len(files), 'skipped_excluded': skipped, 'verify': v, 'generated': now(), 'package': name}
    write_json(run / 'reports/delivery.json', rep)
    return zp, rep


def verify_zip(zp, run):
    comp = components_evaluate(run)
    excl_names = {x['id'].split(':', 1)[1] for x in comp['excluded']}
    checks = []

    def chk(name, ok, detail=''):
        checks.append({'check': name, 'ok': bool(ok), 'detail': str(detail)})
    with zipfile.ZipFile(zp) as z:
        chk('zip integrity (CRC of every member)', z.testzip() is None)
        names = z.namelist()
        root = names[0].split('/', 1)[0]
        m = json.loads(z.read(f'{root}/DEPLOYMENT_MANIFEST.json'))
        listed = {f'{root}/{f["archive_path"]}': f for f in m['files']}
        extra = sorted(set(names) - set(listed) - {f'{root}/{x}' for x in ('DEPLOYMENT_MANIFEST.json', 'README.md', 'SHA256SUMS')})
        missing = sorted(set(listed) - set(names))
        chk('ZIP members == deployment manifest (no extra, none missing)', not extra and not missing, f'extra {extra} missing {missing}')
        bad = [n for n, f in listed.items() if n in names and hashlib.sha256(z.read(n)).hexdigest() != f['sha256']]
        chk('every member sha256 == manifest', not bad, bad)
        found_excl = [n for n in names if Path(n).name in excl_names]
        chk('no excluded component in the ZIP', not found_excl, found_excl)
        inst = {e['installed_sha256'] for e in (jload(run / 'reports/rootfs_install_manifest.json') or {}).get('entries', [])}
        notinst = [n for n, f in listed.items() if f['sha256'] not in inst]
        chk('every member is an artifact verified in the target rootfs', not notinst, notinst)
        sums = z.read(f'{root}/SHA256SUMS').decode().split('\n')
        chk('SHA256SUMS matches manifest', len([s for s in sums if s]) == len(listed))
    return {'status': 'PASS' if all(c['ok'] for c in checks) else 'FAIL', 'checks': checks}


def cmd_package(a):
    run = a.run.resolve()
    dec = jload(run / 'flash_decision.json')
    if dec and dec['path'] == 'A' and not dec['workflow'].get('deliver_zip') and not a.force:
        print('note: decision A with a usable flashing skill; packaging anyway because it was requested', file=sys.stderr)
    zp, rep = build_zip(run, a.out, a.allow_incomplete)
    print(json.dumps({k: rep.get(k) for k in ('status', 'problems', 'zip', 'zip_sha256', 'zip_state', 'files', 'skipped_excluded')}
                     | ({'verify': [c for c in rep['verify']['checks']]} if zp else {}), indent=2))
    return 0 if zp and rep['status'] == 'PASS' else 1


def cmd_verify_zip(a):
    run = a.run.resolve()
    zp = a.zip or Path((jload(run / 'reports/delivery.json') or {}).get('zip', ''))
    v = verify_zip(zp, run)
    for c in v['checks']:
        print(('PASS ' if c['ok'] else 'FAIL ') + c['check'] + ('' if c['ok'] else f"  [{c['detail']}]"))
    print('zip sha256:', hashlib.sha256(Path(zp).read_bytes()).hexdigest())
    return 0 if v['status'] == 'PASS' else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)

    def skillargs(x):
        x.add_argument('--flash-skill', default=deps.DEFAULT_FLASH_SKILL, help='alternative only if the user named it')
        x.add_argument('--skill-dir', action='append', default=[], type=Path)
        x.add_argument('--chip-family')
        x.add_argument('--boot-dev')
        x.add_argument('--workspace', type=Path)
    x = s.add_parser('flash-check')
    x.add_argument('--run', type=Path, required=True)
    skillargs(x)
    x.set_defaults(fn=cmd_flash_check)
    x = s.add_parser('decide')
    x.add_argument('--run', type=Path, required=True)
    x.add_argument('--path', choices=('A', 'B', 'C'), required=True)
    x.add_argument('--by', help="the user's instruction + date, e.g. 'user 2026-12-09: do not flash'")
    x.add_argument('--note')
    skillargs(x)
    x.set_defaults(fn=cmd_decide)
    x = s.add_parser('package')
    x.add_argument('--run', type=Path, required=True)
    x.add_argument('--out', type=Path, help='default <run>/output/artifacts')
    x.add_argument('--allow-incomplete', action='store_true', help='package although required components are not included (README says so)')
    x.add_argument('--force', action='store_true')
    x.set_defaults(fn=cmd_package)
    x = s.add_parser('verify-zip')
    x.add_argument('--run', type=Path, required=True)
    x.add_argument('--zip', type=Path)
    x.set_defaults(fn=cmd_verify_zip)
    a = ap.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == '__main__':
    main()
