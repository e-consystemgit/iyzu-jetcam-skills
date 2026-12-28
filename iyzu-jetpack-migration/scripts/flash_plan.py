#!/usr/bin/env python3
"""Pre-image checks + hand-off to NVIDIA's `jetson-flash-image` skill. THIS SCRIPT NEVER FLASHES.

Division of responsibility:
  iyzu-jetpack-migration (this script): verify the STAGED BSP is a coherent deploy image (artifacts,
      deploy manifest verified, kernel Image mirror, initramfs refreshed after module changes,
      DTBOs + activation method, board conf chain), list the board facts the user must confirm,
      optionally write a target-platform profile for the flash skill, and print the Force Recovery
      Mode gate checklist.
  jetson-flash-image: resolve the profile, RCM detection, EEPROM cross-check, default-user staging,
      the confirm-resolution gate and the flash command itself.

Status: BLOCKED (fix the listed items) or READY-FOR-FLASH-SKILL. `executed` is always False.
--probe-usb runs the read-only `lsusb -d 0955:` to report whether a Jetson in RCM is attached.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import l4t_from_release_file, relocate_path, sha256, workspace_root, write_json  # noqa: E402

# Recovery-mode USB ids per chip family, as documented by NVIDIA's jetson-flash-image skill (preflight 5.2).
CHIPID_FAMILY = {'0x18': 't186', '0x19': 't194', '0x23': 't234', '0x26': 't264'}  # Tegra CHIPID values used in L4T confs
RCM_IDS = {'t234': r'0955:7[0-9a-f]23', 't264': r'0955:7026'}


def conf_chain(l4t, name, seen=None):
    seen = seen if seen is not None else []
    p = l4t / name
    if not p.is_file() or p.resolve() in [s.resolve() for s in seen]:
        return seen
    seen.append(p)
    for inc in re.findall(r'^\s*(?:source|\.)\s+"?\$\{LDK_DIR\}/([^"\s]+)"?', p.read_text(errors='replace'), re.M):
        conf_chain(l4t, inc, seen)
    return seen


def conf_values(files, keys):
    vals = {}
    for f in files:
        t = f.read_text(errors='replace')
        for k in keys:
            for m in re.finditer(rf'^\s*{k}=\"?([^\"\n;]+)\"?', t, re.M):
                vals.setdefault(k, []).append({'value': m[1].strip(), 'file': f.name})
    return vals


def chip_family(vals, chain):
    """Chip family from the conf chain's CHIPID (authoritative), else from tegraNNN DTB names. Unknown -> None
    (no flow tool / RCM id is guessed for an unknown family)."""
    ids = {v['value'].strip(' ;').lower() for v in vals.get('CHIPID', [])}
    if len(ids) == 1:
        return CHIPID_FAMILY.get(next(iter(ids)))  # unknown chip id -> None, never guessed
    m = {re.sub(r'tegra(\d+)', r't\1', x) for lst in vals.values() for v in lst for x in re.findall(r'tegra\d{3}', v['value'])}
    return m.pop() if len(m) == 1 else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True, help='Porting run dir (contains run.json and the staged Linux_for_Tegra)')
    ap.add_argument('--kernel-release', required=True)
    ap.add_argument('--board-conf', help='Board .conf basename without .conf (user-confirmed)')
    ap.add_argument('--boot-dev', help='Boot device the user selected (e.g. nvme0n1p1, mmcblk0p1, internal)')
    ap.add_argument('--module', help='Module part number the user confirmed, e.g. P3767-0000 (from /proc/device-tree/chosen/ids or label)')
    ap.add_argument('--carrier', help='Carrier part number, e.g. P3768-0000, or custom carrier name')
    ap.add_argument('--dtbo', action='append', default=[], help='DTBO expected in kernel/dtb and rootfs/boot')
    ap.add_argument('--overlay-activation', choices=('jetson-io', 'extlinux', 'flash-conf'),
                    help='How the camera overlay is activated (user decision)')
    ap.add_argument('--firmware', action='append', default=[])
    ap.add_argument('--write-profile', action='store_true', help='Write <workspace>/target-platform/<run>.yaml (needs board facts)')
    ap.add_argument('--activate', action='store_true', help='Also point active_target.yml at it (only after the user confirmed the facts)')
    ap.add_argument('--workspace', type=Path)
    ap.add_argument('--probe-usb', action='store_true', help='Read-only lsusb check for a Jetson in RCM')
    ap.add_argument('--flash-skill', default='jetson-flash-image', help='Flashing skill (an alternative only if the user chose it)')
    ap.add_argument('--skill-dir', action='append', default=[], type=Path, help='Extra skill search dir')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()

    run = a.run.resolve()
    ip = run / 'reports' / 'rootfs_install_plan.json'
    # Integration mode: 'target-bsp' (rootfs_install.py installed into the BSP found from the working dir)
    # or legacy 'staged-copy' (stage.py rootfs-cmd into <run>/Linux_for_Tegra).
    mode = 'target-bsp' if ip.is_file() else 'staged-copy'
    if mode == 'target-bsp':
        l4t = Path(json.loads(ip.read_text())['l4t'])
    else:
        meta = json.loads((run / 'run.json').read_text())
        l4t = relocate_path(meta['staging_bsp'], run)
    rootfs = l4t / 'rootfs'
    checks, blockers, user_facts = [], [], []

    def chk(name, ok, detail='', blocking=True):
        checks.append({'check': name, 'ok': bool(ok), 'detail': str(detail)})
        if not ok and blocking:
            blockers.append(f'{name}: {detail}')

    # --- staged image coherence (what promote-image would guarantee) ---
    chk('rootfs present + apply_binaries', (rootfs / 'etc/nv_tegra_release').is_file(), rootfs)
    if mode == 'target-bsp':
        iv = run / 'reports' / 'rootfs_install_verify.json'
        ivs = json.loads(iv.read_text()).get('status') if iv.is_file() else None
        chk('rootfs integration verified (rootfs_install.py verify)', ivs == 'PASS', f'status: {ivs or "not run"}')
    else:
        chk('staging marker', (l4t / '.porting-staging').is_file(), 'staged-copy mode flashes only the staged BSP')
        dv = run / 'reports' / 'deploy_verify.json'
        dvs = json.loads(dv.read_text()).get('status') if dv.is_file() else None
        chk('deploy manifest verified', dvs == 'PASS', f'deploy_manifest.py verify status: {dvs or "not run"}')
    ki, ri = l4t / 'kernel/Image', rootfs / 'boot/Image'
    img = ki.read_bytes() if ki.is_file() else b''
    chk('kernel/Image matches kernel release', f'Linux version {a.kernel_release} '.encode() in img, a.kernel_release)
    if ri.is_file():
        chk('kernel/Image == rootfs/boot/Image (mirror invariant)', ki.stat().st_size == ri.stat().st_size and sha256(ki) == sha256(ri))
    mf = run / 'reports' / ('rootfs_install_manifest.json' if mode == 'target-bsp' else 'deploy_manifest.json')
    manifest = json.loads(mf.read_text()) if mf.is_file() else {}
    chk('deployment manifest exists', manifest, mf)
    # Per-run component register: required components must be INCLUDED; explicit exclusions never block.
    from components import evaluate as components_evaluate
    comp = components_evaluate(run)
    if comp['registered']:
        chk('required package components included (components.py status)', not comp['blocking'],
            'missing: {} | pending compatibility: {} | pending install: {}'.format(
                comp['summary']['MISSING'], comp['summary']['PENDING-COMPATIBILITY'], comp['summary']['PENDING-INSTALL']))
    else:
        chk('component register (components.py init)', False, 'no <run>/components.json: required vs excluded components unknown')
    mods_changed = manifest.get('summary', {}).get('modules_changed') or \
        any(e.get('kind') == 'kernel-module' for e in manifest.get('entries', []))
    if mods_changed:
        newest = max((p.stat().st_mtime for p in (rootfs / 'lib/modules' / a.kernel_release).rglob('*.ko')), default=0) if rootfs.is_dir() else 0
        for f in ('bootloader/l4t_initrd.img', 'rootfs/boot/initrd'):
            p = l4t / f
            chk(f'{f} refreshed after module changes', p.is_file() and p.stat().st_mtime >= newest,
                'run tools/l4t_update_initrd.sh in the staged BSP (NVIDIA module-shadowing rule)')
    # --firmware: name under lib/firmware (a leading lib/firmware/ is accepted); --dtbo: name or build path. Always check
    # the TARGET copies by name (an absolute path joined onto kernel/dtb would test the build file itself).
    for f in a.firmware:
        rel = re.sub(r'^/?(?:lib/firmware/)', '', f)
        chk(f'firmware {rel}', (rootfs / 'lib/firmware' / rel).is_file(), str(rootfs / 'lib/firmware' / rel))
    dtbo_names = [Path(d).name for d in a.dtbo]
    for d in dtbo_names:
        chk(f'dtbo {d} in kernel/dtb', (l4t / 'kernel/dtb' / d).is_file(), '', blocking=False)
        chk(f'dtbo {d} in rootfs/boot', (rootfs / 'boot' / d).is_file())
    ext = rootfs / 'boot/extlinux/extlinux.conf'
    ov = re.findall(r'^\s*OVERLAYS\s+(.+)$', ext.read_text(errors='replace'), re.M) if ext.is_file() else []
    if not a.overlay_activation:
        user_facts.append('overlay activation: jetson-io on the kit after first boot (package default) | extlinux OVERLAYS | '
                          'flash-conf OVERLAY_DTB_FILE')
    elif a.overlay_activation == 'extlinux':
        chk('extlinux OVERLAYS lists the camera DTBO',
            bool(dtbo_names) and all(any(Path(x.strip()).name == d for o in ov for x in o.split(',')) for d in dtbo_names),
            ov or 'none')
    users = [l.split(':')[0] for l in (rootfs / 'etc/passwd').read_text(errors='replace').splitlines()
             if len(l.split(':')) > 2 and l.split(':')[2].isdigit() and 1000 <= int(l.split(':')[2]) < 65534] \
        if (rootfs / 'etc/passwd').is_file() else []

    # --- board facts (never guessed) ---
    chain, vals, fam = [], {}, None
    if a.board_conf:
        chain = conf_chain(l4t, a.board_conf + '.conf')
        chk('board conf chain', chain, [p.name for p in chain])
        vals = conf_values(chain, ['CHIPID', 'DTB_FILE', 'EMMC_CFG', 'OVERLAY_DTB_FILE', 'BPFDTB_FILE', 'TBCDTB_FILE'])
        fam = chip_family(vals, chain)
    else:
        user_facts.append('board .conf (e.g. from the NVIDIA platform catalogue for the module + carrier)')
    for name, v in (('module part number', a.module), ('carrier', a.carrier), ('boot device', a.boot_dev)):
        if not v:
            user_facts.append(name)
    flow = None
    if fam and a.boot_dev:
        # NVIDIA flash-skill matrix covers T234 and T264 only; other families -> no recommendation
        flow = None if fam not in RCM_IDS else 'l4t_initrd_flash.sh' if (fam == 't264' or re.match(r'(nvme|sd[a-z])', a.boot_dev)) else 'flash.sh'
    boardctl = l4t / 'tools/board_automation/boardctl'

    rcm = None
    if a.probe_usb:
        out = subprocess.run(['lsusb', '-d', '0955:'], capture_output=True, text=True).stdout
        pat = RCM_IDS.get(fam or '', r'0955:7[0-9a-f]{3}')
        rcm = {'lsusb': out.strip(), 'rcm_detected': bool(re.search(pat, out)), 'pattern': pat}

    profile_path = None
    if a.write_profile:
        if not (a.board_conf and a.module and a.carrier):
            blockers.append('--write-profile needs --board-conf, --module and --carrier (user-confirmed)')
        else:
            ws = workspace_root(a.workspace)
            tp = ws / 'target-platform'
            tp.mkdir(parents=True, exist_ok=True)
            mod_id, _, mod_sku = a.module.lower().partition('-')
            car_id, _, car_sku = a.carrier.lower().partition('-')
            ver = l4t_from_release_file(l4t / 'nv_tegra/nv_tegra_release') or 'NA'
            profile_path = tp / f'{run.name}.yaml'
            profile_path.write_text(
                f'# Written by iyzu-jetpack-migration flash_plan.py {time.strftime("%Y-%m-%dT%H:%M:%S")} for run {run.name}.\n'
                '# Board facts are user-confirmed; the DUT EEPROM stays authoritative at flash time.\n'
                'reference_devkit:\n'
                f'  name: "{a.board_conf}"\n'
                f'  module:\n    id: "{mod_id}"\n    sku: "{mod_sku or "NA"}"\n'
                f'  carrier:\n    id: "{car_id}"\n    sku: "{car_sku or "NA"}"\n'
                f'  flash_config: "{a.board_conf}.conf"\n'
                'bsp_image:\n'
                f'  root_path: "{l4t.parent}"\n'
                f'  version: "{ver}"\n'
                + (f'# boot device chosen by the user: {a.boot_dev}\n' if a.boot_dev else ''))
            if a.activate:
                (tp / 'active_target.yml').write_text(f'active: {profile_path.name}\n')
            elif not (tp / 'active_target.yml').exists():
                (tp / 'active_target.yml').write_text('active: NA\n')

    if user_facts:
        blockers.append('user must confirm: ' + '; '.join(user_facts))
    # External flashing-skill dependency: rediscovered on every run, never assumed from a previous session
    import deps
    ws_root = workspace_root(a.workspace)
    dep = deps.flash_skill_status(a.flash_skill, deps.skill_roots(a.skill_dir, ws_root), fam, a.boot_dev)
    if blockers:
        status = 'BLOCKED'
    elif dep['status'] != 'AVAILABLE':
        status = 'BLOCKED-INCOMPLETE' if dep['status'] == 'INCOMPLETE' else dep['status']     # image prep is complete; only the flashing-dependent stages pause
    else:
        status = 'READY-FOR-FLASH-SKILL'
    out = {
        'components': {k: comp.get(k) for k in ('status', 'summary', 'excluded', 'blocking')} if comp['registered'] else None,
        'run': str(run), 'integration_mode': mode, 'staged_l4t': str(l4t), 'status': status, 'executed': False,
        'checks': checks, 'blockers': blockers, 'user_facts_needed': user_facts,
        'resolution_preview': {
            'bsp_image': str(l4t), 'flash_conf': (a.board_conf + '.conf') if a.board_conf else None,
            'conf_chain': [p.name for p in chain], 'conf_values': vals, 'chip_family': fam,
            'boot_device': a.boot_dev, 'flow_tool (NVIDIA matrix)': flow,
            'boardctl': str(boardctl) if boardctl.exists() else 'not found: manual recovery buttons',
            'rcm_vid_pid': RCM_IDS.get(fam or ''), 'default_user_in_rootfs': users or 'none (flash skill asks)',
            'overlay_activation': a.overlay_activation, 'extlinux_overlays': ov,
            'kernel_image_sha256': sha256(ki) if ki.is_file() else None},
        'profile_written': str(profile_path) if profile_path else None,
        'usb_probe': rcm,
        'force_recovery_gate': [
            'Show: module, carrier, storage device, staged image path + kernel Image checksum, deploy manifest.',
            'State: flashing ERASES the target storage and rewrites QSPI boot firmware; data on the kit is lost.',
            'Tell the user to put the kit in Force Recovery Mode using the procedure for THIS carrier '
            '(devkit: jumper FC REC to GND / hold REC, then power or reset; or in-tree boardctl -t <target> recovery).',
            'User verifies: correct kit connected over the flashing USB port; kit is in Force Recovery Mode; '
            f'host detects it: lsusb -d 0955: shows {RCM_IDS.get(fam or "", "0955:7x23 (T234) / 0955:7026 (T264)")}.',
            'User explicitly confirms all of: correct kit, Force Recovery Mode, understands data loss, authorizes the flash.',
            'Only then invoke the jetson-flash-image skill (its own preflight + confirm-resolution gate). '
            'No RCM device -> stop and troubleshoot; never assume RCM from a connected cable.'],
        'flash_skill_dependency': dep,
        'next': (f"{a.flash_skill} at {dep['use']} (after the gate). This script has no flash path." if dep.get('use')
                 else 'flashing paused: ' + dep['status'] + '; migration/integration results are kept. '
                      'Install or select a flashing skill, then rerun flash_plan.py.'),
    }
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2))
    sys.exit(0 if status != 'BLOCKED' else 1)


if __name__ == '__main__':
    main()
