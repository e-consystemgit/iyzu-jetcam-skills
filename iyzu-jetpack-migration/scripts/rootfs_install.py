#!/usr/bin/env python3
"""Install verified port artifacts into the TARGET BSP rootfs (the Linux_for_Tegra found from the working
directory by bsp_locate.py), run depmod, refresh the initrd with the target BSP's own procedure, verify.
Resumable, journaled, with backups and rollback. JetPack/L4T-agnostic: every path and the kernel
release come from the target BSP.

  plan     read-only. Discover target, pre-check every artifact, decide destinations and actions:
             modules  : arch + vermagic == target kernel release + deps resolvable + PASS evidence from
                        verify_modules.py / modversions.py (matched by sha256); destination = the stock copy
                        modprobe would load (replace, needs --replace NAME=EVIDENCE) or the target's OOT
                        module dir (new); --module-dest overrides.
             firmware : file name must be requested by the driver/DT (firmware_discovery.json from fw_tool),
                        sha must match the package; destination = <rootfs fw dir>/<same name>; never renamed.
             dtbo     : rootfs boot dir (jetson-io/extlinux) + Linux_for_Tegra/kernel/dtb (flash-conf).
             userspace: --userspace SRC=DEST[:MODE] (ISP libraries, tuning files, apps, scripts); ELF files need a
                        COMPATIBLE userspace_abi.py result for this sha256; overwriting needs --replace-any file:<name>.
           Components excluded in <run>/components.json (components.py) are never installed: planning one is a
           problem; they are listed as excluded, not as missing.
           Snapshot of every stock module (sha256) for the preservation check. Writes reports/rootfs_install_plan.json.
  apply    --authorized (only after the user approved modifying THIS rootfs in this run). Revalidates the plan,
           then runs one privileged worker: sudo -n (cached) | sudo -A with a desktop password dialog
           (SUDO_ASKPASS or scripts/askpass.sh) | sudo on a real terminal. The password never passes through
           this script, its logs or the chat. No way to elevate -> status NEEDS-USER-SUDO + one command.
           Worker: per file backup -> temp copy -> chown/chmod -> atomic rename -> sha check; depmod -b;
           initrd refresh (outputs backed up first); journal after every step (reports/rootfs_install_state.json).
           Rerun = resume: verified steps are skipped after re-hashing; unexpected content is never overwritten.
  verify   read-only; full check table + deployment manifest (reports/rootfs_install_{verify,manifest}.json, .md).
  status   read-only; plan vs. actual rootfs per entry.
  rollback --authorized; restores backups, removes new files, depmod, restores initrd backups.

Test hooks (env): ECON_SUDO (sudo binary), ECON_DEPMOD (depmod binary), ECON_NO_ASKPASS=1 (no dialog).
"""
import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bsp_locate import locate, resolve_in_root  # noqa: E402
from common import elf_arch, elf_modinfo, sha256, write_json  # noqa: E402
from components import entry_component, evaluate as components_evaluate, excluded_ids  # noqa: E402

PLAN, STATE = 'rootfs_install_plan.json', 'rootfs_install_state.json'
KO_SUFFIXES = ('.ko', '.ko.xz', '.ko.zst', '.ko.gz')


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def norm(n):
    for s in KO_SUFFIXES:
        if n.endswith(s):
            n = n[:-len(s)]
    return n.replace('-', '_')


def fsha(p):
    try:
        return sha256(p) if Path(p).is_file() else None
    except PermissionError:
        return 'unreadable'


def meta(p):
    try:
        st = os.stat(p)
        return {'uid': st.st_uid, 'gid': st.st_gid, 'mode': oct(st.st_mode & 0o7777), 'size': st.st_size, 'mtime': st.st_mtime}
    except OSError:
        return None


# ------------------------------------------------------------------------------------------- plan
def module_index(mdir, order):
    """name -> list of (search-dir rank, relpath under mdir). rank follows depmod search order;
    'built-in' = kernel/ (kmod semantics)."""
    rank = {s: i for i, s in enumerate(order)}
    idx = {}
    for p in mdir.rglob('*'):
        if p.is_file() and p.name.endswith(KO_SUFFIXES):
            rel = str(p.relative_to(mdir))
            top = rel.split('/', 1)[0]
            r = rank.get('built-in' if top == 'kernel' else top, len(order))
            idx.setdefault(norm(p.name), []).append((r, rel))
    for v in idx.values():
        v.sort()
    return idx


def builtin_names(mdir):
    f = mdir / 'modules.builtin'
    return {norm(Path(l.strip()).name) for l in f.read_text(errors='replace').splitlines()} if f.is_file() else set()


def load_evidence(files):
    verify, crc = {}, {}
    for f in files:
        d = json.loads(Path(f).read_text())
        mods = d.get('modules', []) if isinstance(d, dict) else []
        for m in mods:
            path = m.get('module')
            sh = m.get('sha256') or (fsha(path) if path else None)
            if not sh:
                continue
            if 'vermagic_ok' in m:
                verify[sh] = {'report': str(f), 'status': d.get('status'), 'unresolved': m.get('unresolved') or m.get('undefined_unresolved') or []}
            if 'crc_mismatches' in m:
                crc[sh] = {'report': str(f), 'status': d.get('status'), 'mismatches': m['crc_mismatches'],
                           'provider_unknown': m.get('provider_unknown', [])}
    return verify, crc


def extlinux_default_fdt(text):
    """FDT value of the DEFAULT label ('' when the label has none; None when there is no DEFAULT label)."""
    lines = text.splitlines()
    default = next((l.split(None, 1)[1].strip() for l in lines if l.strip().upper().startswith('DEFAULT ')), None)
    start = next((i for i, l in enumerate(lines) if l.strip().split(None, 1) == ['LABEL', default]), None) \
        if default else None
    if start is None:
        return None
    for l in lines[start + 1:]:
        t = l.strip()
        if t.upper().startswith('LABEL '):
            break
        if t.upper().startswith('FDT ') and not l.lstrip().startswith('#'):
            return t.split(None, 1)[1].strip()
    return ''


def extlinux_with_overlays(text, dtbos, fdt=None):
    """Return extlinux.conf text with OVERLAYS for the DEFAULT label extended by /boot/<dtbo> (idempotent).
    fdt: path written as `FDT <fdt>` when the DEFAULT label has no FDT line (an existing FDT is never changed).
    Raises ValueError when there is no DEFAULT label block."""
    lines = text.splitlines()
    default = next((l.split(None, 1)[1].strip() for l in lines if l.strip().upper().startswith('DEFAULT ')), None)
    start = next((i for i, l in enumerate(lines) if l.strip().split(None, 1) == ['LABEL', default]), None) \
        if default else None
    if start is None:
        raise ValueError('extlinux.conf has no DEFAULT label block')
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip().upper().startswith('LABEL ') or lines[i].lstrip().startswith('#')), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    want = [f'/boot/{d}' for d in dtbos]
    ov = next((i for i in range(start + 1, end) if lines[i].strip().upper().startswith('OVERLAYS')), None)
    if ov is not None:
        have = [x.strip() for x in lines[ov].strip().split(None, 1)[1].split(',')] if len(lines[ov].split()) > 1 else []
        lines[ov] = lines[ov][:len(lines[ov]) - len(lines[ov].lstrip())] + 'OVERLAYS ' + \
            ','.join(have + [w for w in want if w not in have])
    else:
        indent = lines[start + 1][:len(lines[start + 1]) - len(lines[start + 1].lstrip())] if end > start + 1 else '      '
        lines.insert(end, f'{indent}OVERLAYS {",".join(want)}')
    if fdt and not any(lines[i].strip().upper().startswith('FDT ') for i in range(start + 1, end + 1)
                       if i < len(lines) and not lines[i].lstrip().startswith('#')):
        lx = next((i for i in range(start + 1, end) if lines[i].strip().upper().startswith('LINUX ')), start)
        indent = lines[lx][:len(lines[lx]) - len(lines[lx].lstrip())] if lx > start else '      '
        lines.insert(lx + 1, f'{indent}FDT {fdt}')
    return '\n'.join(lines) + '\n'


def plan(a):
    run = a.run.resolve()
    st0 = load_state(run / 'reports' / STATE)
    done = [k for k, v in st0.get('steps', {}).items() if v.get('status') in ('installed', 'verified-present')]
    old = json.loads((run / 'reports' / PLAN).read_text()) if a.extend and (run / 'reports' / PLAN).is_file() else None
    if done and not (a.replan or old):
        sys.exit(f'{len(done)} files are already installed by the current plan (state {STATE}); re-planning would lose '
                 'the stock checksums/backups rollback relies on. Use --extend to ADD entries (existing ones kept '
                 'verbatim), verify/status, rollback first, or --replan (keeps the old plan as rootfs_install_plan.<time>.json).')
    if done and not old and (run / 'reports' / PLAN).is_file():
        (run / 'reports' / PLAN).rename(run / 'reports' / f"rootfs_install_plan.{now().replace(':', '')}.json")
    loc = locate(a.cwd, a.bsp)
    if loc['status'] != 'FOUND':
        print(json.dumps(loc, indent=2))
        sys.exit(2 if loc['status'] == 'NOT-FOUND' else 3)
    b = loc['bsp']
    l4t, rootfs, kr = Path(b['l4t']), Path(b['rootfs']), b['kernel_release']
    mdir = resolve_in_root(rootfs, f'lib/modules/{kr}')
    order = b['depmod_search_order']
    idx = module_index(mdir, order)
    builtins = builtin_names(mdir)
    stock_arch = None
    for v in idx.values():
        try:
            stock_arch = elf_modinfo(mdir / v[0][1])['arch']
            break
        except (ValueError, OSError):
            continue
    verify_ev, crc_ev = load_evidence(a.evidence or [p for p in (run / 'reports/module_verify.json', run / 'reports/crc_new_modules.json') if p.is_file()])
    replace = dict(x.split('=', 1) for x in a.replace)
    replace = {norm(k): v for k, v in replace.items()}
    mdest = {norm(k): v for k, v in (x.split('=', 1) for x in a.module_dest)}
    owner = [int(x) for x in a.owner.split(':')]
    planned_names = {norm(Path(m).name) for m in a.module}
    entries, problems = [], []

    def add(e):
        e.setdefault('problems', [])
        problems.extend(f"{e['id']}: {p}" for p in e['problems'])
        entries.append(e)

    for m in map(Path, a.module):
        m = m.resolve()
        e = {'id': f'module:{m.name}', 'kind': 'kernel-module', 'source': str(m), 'root': 'rootfs',
             'owner': owner, 'mode': '0o644', 'problems': [], 'checks': {}}
        if not m.is_file():
            e['problems'].append('build artifact missing')
            add(e)
            continue
        e['source_sha256'] = sha256(m)
        try:
            mi = elf_modinfo(m)
        except ValueError as x:
            e['problems'].append(str(x))
            add(e)
            continue
        vm = (mi['vermagic'] or '').split()
        e['checks'] = {'arch': mi['arch'], 'arch_ok': mi['arch'] == (stock_arch or 'aarch64'),
                       'vermagic': mi['vermagic'], 'vermagic_ok': bool(vm) and vm[0] == kr,
                       'modversions': 'modversions' in vm, 'signed': mi['signed'], 'depends': mi['depends']}
        missing = [d for d in mi['depends'] if norm(d) not in idx and norm(d) not in planned_names and norm(d) not in builtins]
        e['checks']['depends_unresolved'] = missing
        ve, ce = verify_ev.get(e['source_sha256']), crc_ev.get(e['source_sha256'])
        e['checks']['verify_evidence'] = ve
        e['checks']['crc_evidence'] = ce
        if not e['checks']['arch_ok']:
            e['problems'].append(f"arch {mi['arch']} != target {stock_arch}")
        if not e['checks']['vermagic_ok']:
            e['problems'].append(f"vermagic {mi['vermagic']} != target kernel release {kr}")
        if missing:
            e['problems'].append(f'dependencies not in target rootfs or plan: {missing}')
        if not ve or ve['status'] != 'PASS':
            e['problems'].append('no PASS verify_modules.py evidence for this exact binary (sha256)')
        if e['checks']['modversions'] and (not ce or ce['mismatches'] or ce['status'] != 'PASS'):
            e['problems'].append('MODVERSIONS module without a PASS modversions.py report for this exact binary')
        n = norm(m.name)
        stock = idx.get(n, [])
        e['stock_copies'] = [f'lib/modules/{kr}/{r}' for _, r in stock]
        if n in mdest:
            rel = mdest[n].strip('/')
            rel = rel if rel.endswith('.ko') else f'{rel}/{m.name}'
        elif stock:
            rel = str(Path(stock[0][1]).with_name(m.name))   # the copy modprobe resolves today
        elif b.get('oot_module_dir'):
            rel = str(Path(b['oot_module_dir']).relative_to(f'lib/modules/{kr}') / m.name)
        else:
            rel = None
            e['problems'].append('no destination: target has no OOT module dir in its depmod search path; pass --module-dest')
        if rel:
            e['dest'] = f'lib/modules/{kr}/{rel}'
            top = rel.split('/', 1)[0]
            if (('built-in' if top == 'kernel' else top) not in order) and order != ['built-in']:
                e['problems'].append(f'destination dir {top}/ is not in the target depmod search order {order}')
            same = [s for s in stock if s[1] == rel]
            winner = stock[0][1] if stock else None
            e['stock_winner'] = f'lib/modules/{kr}/{winner}' if winner else None
            e['remove_stock'] = [f'lib/modules/{kr}/{winner}'] if winner and winner != rel and \
                Path(winner).parent == Path(rel).parent and not winner.endswith('.ko') else []
            if same or e['remove_stock']:
                e['action'] = 'replace'
                st = mdir / (same[0][1] if same else winner)
                e['stock_sha256'] = fsha(st)
                if e['stock_sha256'] == e['source_sha256']:
                    e['action'] = 'identical'
                elif n not in replace:
                    e['problems'].append('a stock module exists at the destination; replacing it needs evidence '
                                         '(--replace NAME=EVIDENCE, e.g. the e-con OOT hunks applied to its source)')
                else:
                    e['replace_evidence'] = replace[n]
            else:
                e['action'] = 'new'
                if stock:
                    better = [s for s in stock if s[0] < order.index(top) if top in order]
                    if better:
                        e['problems'].append(f'a higher-priority copy would shadow the new module: {better[0][1]}')
            e['shadowed_by_install'] = [c for c in e['stock_copies'] if c != e['dest'] and c not in e['remove_stock']]
        add(e)

    fw_ev = {}
    fdisc = a.fw_evidence or run / 'reports/firmware_discovery.json'
    if Path(fdisc).is_file():
        for f in json.loads(Path(fdisc).read_text()).get('firmware', []):
            fw_ev[f['name']] = f
    for f in map(Path, a.firmware):
        f = f.resolve()
        e = {'id': f'firmware:{f.name}', 'kind': 'firmware', 'source': str(f), 'root': 'rootfs', 'owner': owner,
             'mode': '0o644', 'problems': []}
        if not f.is_file():
            e['problems'].append('firmware source missing in the package: stop; never create a placeholder')
            add(e)
            continue
        e['source_sha256'] = sha256(f)
        ev = fw_ev.get(f.name)
        e['request_evidence'] = ev and {'source': ev.get('source'), 'package_sha256': ev.get('package_sha256'),
                                        'requested_destination': ev.get('destination')}
        if not ev:
            e['problems'].append(f'{f.name} is not a name the driver/DT requests (fw_tool.py discover evidence: {fdisc})')
        elif ev.get('package_sha256') and ev['package_sha256'] != e['source_sha256']:
            e['problems'].append('sha256 differs from the package file recorded at discovery')
        if not b.get('firmware_dir'):
            e['problems'].append('target rootfs has no lib/firmware')
        e['dest'] = f"{b.get('firmware_dir') or 'lib/firmware'}/{f.name}"
        cur = fsha(resolve_in_root(rootfs, e['dest']))
        e['stock_sha256'] = cur
        e['action'] = 'new' if cur is None else 'identical' if cur == e['source_sha256'] else 'replace'
        if e['action'] == 'replace' and f'firmware:{f.name}' not in a.replace_any:
            e['problems'].append('a different file with this name exists in the target; not overwriting without evidence')
        add(e)

    l4t_owner = [l4t.stat().st_uid, l4t.stat().st_gid]
    for d in map(Path, a.dtbo):
        d = d.resolve()
        targets = []
        if b.get('dtbo_rootfs_dir'):
            targets.append(('rootfs', f"{b['dtbo_rootfs_dir']}/{d.name}", owner))
        if b.get('dtbo_l4t_dir') and not a.no_l4t_dtb:
            targets.append(('l4t', f"{b['dtbo_l4t_dir']}/{d.name}", l4t_owner))
        if not targets:
            add({'id': f'dtbo:{d.name}', 'kind': 'device-tree', 'source': str(d), 'problems': ['no DTBO destination in the target']})
        for root, rel, own in targets:
            e = {'id': f'dtbo:{d.name}@{root}', 'kind': 'device-tree', 'source': str(d), 'root': root, 'dest': rel,
                 'owner': own, 'mode': '0o644', 'problems': []}
            if not d.is_file():
                e['problems'].append('DTBO build output missing')
                add(e)
                continue
            e['source_sha256'] = sha256(d)
            cur = fsha(resolve_in_root(rootfs, rel) if root == 'rootfs' else l4t / rel)
            e['stock_sha256'] = cur
            e['action'] = 'new' if cur is None else 'identical' if cur == e['source_sha256'] else 'replace'
            if e['action'] == 'replace' and f'dtbo:{d.name}' not in a.replace_any:
                e['problems'].append('a different DTBO with this name exists; not overwriting without evidence')
            add(e)

    abi = {}
    ua = run / 'reports/userspace_abi.json'
    if ua.is_file():
        for r in json.loads(ua.read_text()).get('results', []):
            abi[r.get('sha256')] = r.get('status')
    def userspace(srcs, dest, mode, component=None, eid=None):
        f = Path(srcs).resolve()
        e = {'id': eid or f'file:{f.name}', 'kind': 'userspace', 'source': str(f), 'root': 'rootfs', 'owner': owner,
             'mode': oct(int(mode or '644', 8)), 'problems': []}
        if component:
            e['component'] = component
        if not dest or dest.startswith('/') and dest.strip('/') == '':
            e['problems'].append('--userspace needs SRC=DEST (destination relative to the rootfs)')
        e['dest'] = dest.strip('/')
        if not f.is_file():
            e['problems'].append('source missing')
            add(e)
            return
        e['source_sha256'] = sha256(f)
        if elf_arch(f):
            st_ = abi.get(e['source_sha256'])
            e['checks'] = {'userspace_abi': st_}
            if st_ != 'COMPATIBLE':
                e['problems'].append(f'userspace_abi.py status for this binary: {st_ or "not run"} (needs COMPATIBLE)')
        cur = fsha(resolve_in_root(rootfs, e['dest'])) if e['dest'] else None
        e['stock_sha256'] = cur
        e['action'] = 'new' if cur is None else 'identical' if cur == e['source_sha256'] else 'replace'
        if e['action'] == 'replace' and e['id'] not in a.replace_any:
            e['problems'].append('a different file exists at the destination; not overwriting without --replace-any file:<name>')
        add(e)

    for spec in a.userspace:
        srcs, _, rest = spec.partition('=')
        dest, _, mode = rest.partition(':')
        userspace(srcs, dest, mode)
    # ISP tuning files registered for this run (only *.isp directly in the package misc/), unless excluded:
    # installed unchanged under their own names into the NVIDIA camera settings dir. None registered => nothing.
    from components import ISP_ACTIVE_NAME, ISP_SETTINGS_DIR, load as components_load
    reg = components_load(run)['components']
    given = {Path(x.split('=', 1)[0]).name for x in a.userspace}
    if not a.no_isp:
        for cid, c in sorted(reg.items()):
            name = cid.split(':', 1)[1]
            if c['category'] == 'isp-tuning' and c['decision'] == 'required' and name not in given and \
                    not (old and any(e['id'] == f'file:{name}' for e in old['entries'])):
                userspace(c['source'] or name, c.get('dest') or f'{ISP_SETTINGS_DIR}/{name}', '644', cid)
        # Active ISP override: only the file the USER selected for this run (components.py isp-select) is also
        # installed as camera_overrides.isp, the name NVIDIA's camera core loads. Never chosen by the skill.
        act = components_load(run).get('isp_active')
        aid = f'file:{ISP_ACTIVE_NAME}'
        if act and not (old and any(e['id'] == aid for e in old['entries'])):
            c = reg.get(act['component'])
            if not c or c['category'] != 'isp-tuning':
                problems.append(f"isp_active: {act['component']} is not an ISP tuning component of this run")
            elif Path(c['source'] or '').name == ISP_ACTIVE_NAME:
                pass   # the package already ships camera_overrides.isp: installed under its own name above
            else:
                userspace(c['source'], f'{ISP_SETTINGS_DIR}/{ISP_ACTIVE_NAME}', '644', act['component'], aid)
                entries[-1]['active_isp_selected_by'] = act.get('by')

    # DTBO activation through extlinux.conf OVERLAYS (user's choice of overlay; never picked by the skill).
    if a.extlinux_overlay:
        xl = rootfs / 'boot/extlinux/extlinux.conf'
        # DTBO entries are kind 'device-tree' (see dtbo planning above); 'dtbo' kept for older plan files
        known = {e['dest'] for e in entries if e['kind'] in ('device-tree', 'dtbo') and e.get('dest')} | \
                ({e['dest'] for e in old['entries'] if e['kind'] in ('device-tree', 'dtbo') and e.get('dest')} if old else set())
        xid = 'activation:extlinux.conf'
        prev = next((e for e in old['entries'] if e['id'] == xid), None) if old else None
        missing = [d for d in a.extlinux_overlay if f'boot/{d}' not in known and not (rootfs / 'boot' / d).is_file()]
        if prev:
            if prev.get('overlays') != [f'/boot/{d}' for d in a.extlinux_overlay]:
                problems.append(f"{xid}: already installed with {prev.get('overlays')}; roll back before changing overlays")
        elif missing:
            problems.append(f'{xid}: {missing} not planned/installed under /boot')
        elif not xl.is_file():
            problems.append(f'{xid}: target has no boot/extlinux/extlinux.conf')
        elif extlinux_default_fdt(xl.read_text()) == '' and not a.extlinux_fdt:
            problems.append(f'{xid}: the DEFAULT label has no FDT line. OVERLAYS without FDT was ignored by UEFI on '
                            'R39.2.0 (Orin Nano devkit, 2026-12-09); Jetson-IO always writes both. Pass --extlinux-fdt '
                            "<the board's DTB_FILE> (written as FDT /boot/dtb/kernel_<DTB_FILE>, the copy the flash tool puts "
                            'in the rootfs), or activate with Jetson-IO on the target instead')
        elif a.extlinux_fdt and not (l4t / 'kernel' / 'dtb' / a.extlinux_fdt).is_file():
            problems.append(f'{xid}: --extlinux-fdt {a.extlinux_fdt}: not in {l4t}/kernel/dtb (use the board conf DTB_FILE)')
        else:
            gen = run / 'build' / 'extlinux' / 'extlinux.conf'
            gen.parent.mkdir(parents=True, exist_ok=True)
            try:
                gen.write_text(extlinux_with_overlays(xl.read_text(), a.extlinux_overlay,
                                                      f'/boot/dtb/kernel_{a.extlinux_fdt}' if a.extlinux_fdt else None))
            except ValueError as ex:
                problems.append(f'{xid}: {ex}')
            else:
                if xid not in a.replace_any:
                    a.replace_any.append(xid)   # --extlinux-overlay is the explicit authorization; backup still taken
                userspace(str(gen), 'boot/extlinux/extlinux.conf', '644', 'activation:extlinux', xid)
                entries[-1]['overlays'] = [f'/boot/{d}' for d in a.extlinux_overlay]
                if a.extlinux_fdt:
                    entries[-1]['fdt'] = f'/boot/dtb/kernel_{a.extlinux_fdt}'
                    entries[-1]['fdt_note'] = ('the flash tool copies kernel/dtb/<DTB_FILE> to rootfs/boot/dtb/kernel_<DTB_FILE> '
                                               'when flashing; on a host rootfs it may be absent until then')

    # Per-run component decisions (components.json): excluded components are never installed.
    excl = excluded_ids(run)
    by_name = {}
    for cid in reg:
        by_name.setdefault(cid.split(':', 1)[1], []).append(cid)
    for e in entries:
        e['component'] = e.get('component') or entry_component(e)
        if e['kind'] == 'userspace' and len(by_name.get(Path(e['source']).name, [])) == 1:
            e['component'] = by_name[Path(e['source']).name][0]     # e.g. library:<name>, isp-tuning:<name>
        if e['component'] in excl:
            msg = f"component {e['component']} is EXCLUDED for this run ({excl[e['component']]['reason']}); drop it or 'components.py include' it"
            e['problems'].append(msg)
            problems.append(f"{e['id']}: {msg}")

    preserve = {}
    for name in a.preserve:
        preserve[name] = [{'path': f'lib/modules/{kr}/{r}', 'sha256': fsha(mdir / r)} for _, r in idx.get(norm(name), [])]
        if not preserve[name]:
            problems.append(f'preserve:{name}: not present in the target rootfs')
    snapshot = {f'lib/modules/{kr}/{r}': fsha(mdir / r) for v in idx.values() for _, r in v}
    initrd = {o: fsha(l4t / o) for o in b['initrd']['outputs']}
    p = {'schema': 1, 'created': now(), 'run': str(run), 'cwd': loc['cwd'], 'l4t': str(l4t), 'rootfs': str(rootfs),
         'l4t_release': b.get('l4t_release'), 'kernel_release': kr, 'depmod_search_order': order,
         'system_map': b.get('system_map'), 'initrd': b['initrd'], 'initrd_before': initrd,
         'dtbo_activation_mechanisms': b['dtbo_activation_mechanisms'],
         'rootfs_writable_by_user': b['rootfs_writable_by_user'], 'top_level_symlinks': b['top_level_symlinks'],
         'entries': entries, 'preserve': preserve, 'stock_module_snapshot': snapshot,
         'excluded_components': [dict(zip(('item', 'reason'), x.split('=', 1))) for x in a.excluded] +
                                [{'item': cid, 'reason': c['reason'], 'decided_by': c['decided_by'], 'source': 'components.json'}
                                 for cid, c in excl.items()],
         'problems': problems, 'status': 'READY' if not problems else 'BLOCKED',
         'needs_privilege': not b['rootfs_writable_by_user']}
    if old:
        # --extend: existing entries (with their stock checksums/backups) are kept verbatim; only new ids are added.
        if (old['rootfs'], old['kernel_release']) != (p['rootfs'], p['kernel_release']):
            sys.exit('--extend: target rootfs/kernel differ from the existing plan')
        ids = {e['id'] for e in old['entries']}
        added = [e for e in entries if e['id'] not in ids]
        for k in ('entries', 'stock_module_snapshot', 'preserve', 'initrd_before', 'created'):
            p[k] = old[k]
        p['entries'] = old['entries'] + added
        act = components_load(run).get('isp_active')
        for e in p['entries']:
            if act and e['id'] == f'file:{ISP_ACTIVE_NAME}' and e.get('component') != act['component']:
                src = reg.get(act['component'], {}).get('source')
                if src and Path(src).is_file() and sha256(src) == e['source_sha256']:
                    p.setdefault('reattributed', []).append({'time': now(), 'id': e['id'], 'from': e.get('component'),
                                                             'to': act['component'], 'by': act.get('by'),
                                                             'reason': 'identical content (sha256): no reinstall'})
                    e.update(component=act['component'], source=str(Path(src).resolve()),
                             active_isp_selected_by=act.get('by'))
                else:
                    problems.append(f"{e['id']}: active ISP selection changed to {act['component']} with different content; "
                                    'roll back the installed camera_overrides.isp first')
        p['extended'] = old.get('extended', []) + [{'time': now(), 'added': [e['id'] for e in added]}]
        sticky = [e['id'] for e in added] + [f'file:{ISP_ACTIVE_NAME}', 'activation:extlinux.conf']
        problems = [x for x in problems if any(x.startswith(i + ': ') for i in sticky) or x.startswith('preserve:')]
        p['problems'], p['status'] = problems, 'READY' if not problems else 'BLOCKED'
        entries = added
    out = run / 'reports' / PLAN
    if old and problems:
        out = run / 'reports' / 'rootfs_install_plan.extend-blocked.json'   # the applied plan stays untouched
    out.parent.mkdir(parents=True, exist_ok=True)
    write_json(out, p)
    summary = {'status': p['status'], 'l4t': p['l4t'], 'rootfs': p['rootfs'], 'kernel_release': kr,
               'entries': [{k: e.get(k) for k in ('id', 'dest', 'action', 'problems')} for e in entries],
               'preserve': {k: [x['path'] for x in v] for k, v in p['preserve'].items()}, 'problems': problems, 'plan': str(out)}
    print(json.dumps(summary, indent=2))
    sys.exit(0 if not problems else 1)


# ------------------------------------------------------------------------------------------- privilege
def askpass_helper():
    if os.environ.get('ECON_NO_ASKPASS'):
        return None
    if os.environ.get('SUDO_ASKPASS'):
        return os.environ['SUDO_ASKPASS']
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return None
    if any(shutil.which(t) for t in ('zenity', 'kdialog', 'ssh-askpass')) or Path('/usr/lib/ssh/ssh-askpass').exists():
        return str(HERE / 'askpass.sh')
    return None


def elevate():
    """-> (argv prefix, method, env) or (None, reason, None). Never handles a password itself."""
    if os.geteuid() == 0:
        return [], 'already-root', None
    sudo = os.environ.get('ECON_SUDO', 'sudo')
    if not shutil.which(sudo):
        return None, 'sudo not installed', None
    if subprocess.run([sudo, '-n', 'true'], capture_output=True).returncode == 0:
        return [sudo, '-n'], 'sudo (cached credentials)', None
    ap = askpass_helper()
    if ap:
        return [sudo, '-A'], f'sudo -A (password dialog on the desktop via {Path(ap).name})', dict(os.environ, SUDO_ASKPASS=ap)
    if sys.stdin.isatty():
        return [sudo], 'sudo (terminal prompt)', None
    return None, 'NEEDS-USER-SUDO', None


def run_worker(a, op):
    run = a.run.resolve()
    planf = run / 'reports' / PLAN
    statef = run / 'reports' / STATE
    argv = [sys.executable, '-I', str(Path(__file__).resolve()), '_worker', '--op', op, '--plan', str(planf),
            '--state', str(statef), '--uid', str(os.getuid()), '--gid', str(os.getgid())]
    # Always one privileged worker: root-owned rootfs files, root:root ownership and the initrd chroot need it.
    pre, method, env = elevate()
    st = load_state(statef)
    st.setdefault('attempts', []).append({'time': now(), 'op': op, 'privilege': method})
    write_json(statef, st)
    if pre is None:
        cmd = 'sudo ' + ' '.join(argv)
        print(json.dumps({'status': 'NEEDS-USER-SUDO', 'reason': 'no cached sudo, no desktop password dialog, no terminal',
                          'run_this_one_command': f'! {cmd}', 'then': f'python3 {Path(__file__).resolve()} verify --run {run}'}, indent=2))
        st['attempts'][-1]['result'] = 'NEEDS-USER-SUDO'
        write_json(statef, st)
        return 4
    print(f'[rootfs_install] {op}: privilege = {method}', file=sys.stderr)
    r = subprocess.run(pre + argv, env=env, capture_output=True, text=True)
    sys.stderr.write(r.stderr[-4000:])
    print(r.stdout[-6000:])
    st = load_state(statef)
    started = st['attempts'][-1].get('worker')
    if r.returncode != 0 and not started:
        st['attempts'][-1]['result'] = 'SUDO-FAILED'
        st['attempts'][-1]['error'] = (r.stderr.strip().splitlines() or ['?'])[-1][:300]
        write_json(statef, st)
        print(json.dumps({'status': 'SUDO-FAILED', 'error': st['attempts'][-1]['error'],
                          'note': 'authentication failed or was cancelled; nothing in the rootfs was changed by this attempt'}, indent=2))
        return 5
    return r.returncode


def load_state(f):
    try:
        return json.loads(Path(f).read_text())
    except (OSError, ValueError):
        return {'schema': 1, 'steps': {}}


# ------------------------------------------------------------------------------------------- worker (privileged)
class Stop(Exception):
    pass


def worker(a):
    p = json.loads(Path(a.plan).read_text())
    statef = Path(a.state)
    st = load_state(statef)
    st['worker_started_at'], st['worker_pid_last'] = now(), os.getpid()
    if st.get('attempts'):
        st['attempts'][-1]['worker'] = True
    uid, gid = int(a.uid), int(a.gid)
    run = Path(p['run'])
    l4t, rootfs, kr = Path(p['l4t']), Path(p['rootfs']), p['kernel_release']
    backup = run / 'backup'

    def save():
        write_json(statef, st)
        try:
            os.chown(statef, uid, gid)
        except OSError:
            pass

    def step(key, **kv):
        st['steps'].setdefault(key, {}).update(kv, time=now())
        save()

    def dest_of(e, rel=None):
        rel = rel or e['dest']
        return resolve_in_root(rootfs, rel) if e.get('root', 'rootfs') == 'rootfs' else Path(os.path.realpath(l4t)) / rel

    def mkparents(path, owner):
        missing = []
        d = path.parent
        while not d.exists():
            missing.append(d)
            d = d.parent
        for d in reversed(missing):
            d.mkdir(mode=0o755)
            os.chown(d, *owner)

    def do_backup(e, src, rel):
        b = backup / e.get('root', 'rootfs') / rel
        if b.is_file() and fsha(b) == e['stock_sha256']:
            return b
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, b)
        if fsha(b) != fsha(src):
            raise Stop(f'backup of {rel} failed checksum')
        for x in [b, *b.parents]:
            if x == run:
                break
            try:
                os.chown(x, uid, gid)
            except OSError:
                pass
        return b

    def install(e, dst):
        owner, mode = e['owner'], int(e['mode'], 8)
        mkparents(dst, owner)
        fd, tmp = tempfile.mkstemp(prefix='.econ-install-', dir=dst.parent)
        try:
            with os.fdopen(fd, 'wb') as out, open(e['source'], 'rb') as src:
                shutil.copyfileobj(src, out)
                out.flush()
                os.fsync(out.fileno())
            os.chown(tmp, *owner)
            os.chmod(tmp, mode)
            os.replace(tmp, dst)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        got = fsha(dst)
        if got != e['source_sha256']:
            raise Stop(f'{e["dest"]}: installed sha256 {got} != source {e["source_sha256"]}')

    if a.op == 'apply':
        mods_changed = False
        try:
            for e in p['entries']:
                if e.get('problems'):
                    raise Stop(f"{e['id']} has unresolved plan problems")
                if fsha(e['source']) != e['source_sha256']:
                    raise Stop(f"{e['id']}: source changed since planning ({e['source']})")
                key = f"install:{e['id']}"
                dst = dest_of(e)
                cur = fsha(dst)
                md = meta(dst)
                ok_meta = md and [md['uid'], md['gid']] == e['owner'] and md['mode'] == e['mode']
                if cur == e['source_sha256'] and ok_meta and not any(dest_of(e, r).exists() for r in e.get('remove_stock', [])):
                    step(key, status='verified-present', dest=str(dst), sha256=cur)
                    continue
                if cur == e['source_sha256']:
                    os.chown(dst, *e['owner'])
                    os.chmod(dst, int(e['mode'], 8))
                elif cur is None or cur == e.get('stock_sha256'):
                    if cur is None and e['action'] == 'replace' and not st['steps'].get(key, {}).get('backup'):
                        raise Stop(f"{e['id']}: stock file vanished before backup; refusing")
                    if cur is not None and e['action'] == 'replace':
                        b = do_backup(e, dst, e['dest'])
                        step(key, backup=str(b), backup_sha256=fsha(b))
                    install(e, dst)
                else:
                    raise Stop(f"{e['id']}: {dst} has unexpected content (sha {cur}); not overwriting")
                for r in e.get('remove_stock', []):
                    rp = dest_of(e, r)
                    if rp.exists():
                        b = do_backup(dict(e, stock_sha256=fsha(rp)), rp, r)
                        rp.unlink()
                        step(key, removed_stock=r, removed_backup=str(b))
                step(key, status='installed', dest=str(dst), sha256=fsha(dst), owner=e['owner'], mode=e['mode'])
                mods_changed |= e['kind'] == 'kernel-module'
            # depmod
            mdir = resolve_in_root(rootfs, f'lib/modules/{kr}')
            dep = mdir / 'modules.dep'
            txt = dep.read_text(errors='replace') if dep.is_file() else ''
            want = [e['dest'].split(f'lib/modules/{kr}/', 1)[1] for e in p['entries'] if e['kind'] == 'kernel-module']
            newest = max((os.stat(dest_of(e)).st_mtime for e in p['entries'] if e['kind'] == 'kernel-module'), default=0)
            if want and (mods_changed or any(f'{w}:' not in txt for w in want) or not dep.is_file() or dep.stat().st_mtime < newest):
                cmd = [os.environ.get('ECON_DEPMOD', 'depmod'), '-b', str(rootfs)]
                for c in ('etc/depmod.d', 'usr/lib/depmod.d', 'lib/depmod.d'):
                    cp = resolve_in_root(rootfs, c)
                    if cp.is_dir() and str(cp) not in cmd:
                        cmd += ['-C', str(cp)]
                if p.get('system_map'):
                    cmd += ['-e', '-F', p['system_map']]
                cmd.append(kr)
                r = subprocess.run(cmd, capture_output=True, text=True)
                step('depmod', cmd=' '.join(cmd), rc=r.returncode, output=(r.stdout + r.stderr)[-3000:])
                if r.returncode != 0:
                    raise Stop(f'depmod failed rc={r.returncode}')
                mods_changed = True
            else:
                step('depmod', status='verified-current')
            # initrd
            ini = p['initrd']
            outs = [l4t / o for o in ini['outputs']]
            stale = any(not o.is_file() or o.stat().st_mtime < newest for o in outs)
            if want and (mods_changed or stale or st['steps'].get('initrd', {}).get('rc') not in (0, None) or 'initrd' not in st['steps']):
                if not ini.get('tool'):
                    raise Stop('initrd: ' + (ini.get('note') or 'no procedure'))
                for o in ini['outputs']:
                    src = l4t / o
                    b = backup / 'initrd' / o
                    if src.is_file() and not b.is_file():
                        b.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, b)
                        for x in [b, *b.parents]:
                            if x == run:
                                break
                            os.chown(x, uid, gid)
                before = {o: meta(l4t / o) for o in ini['outputs']}
                r = subprocess.run([ini['tool']], cwd=str(l4t), capture_output=True, text=True)
                after = {o: meta(l4t / o) for o in ini['outputs']}
                step('initrd', cmd=f"cd {l4t} && {ini['tool']}", rc=r.returncode, output=(r.stdout + r.stderr)[-4000:],
                     before=before, after=after, sha256={o: fsha(l4t / o) for o in ini['outputs']})
                if r.returncode != 0:
                    raise Stop(f'initrd refresh failed rc={r.returncode}')
                if any(not after[o] or (before[o] and after[o]['mtime'] <= before[o]['mtime']) for o in ini['outputs']):
                    raise Stop('initrd refresh returned 0 but its outputs were not rewritten')
            elif want:
                step('initrd', status='verified-current')
            st['result'] = 'APPLIED'
        except (Stop, OSError, subprocess.SubprocessError) as x:
            st['result'] = 'FAILED'
            st['error'] = f'{type(x).__name__}: {x}'
            save()
            print(json.dumps({'status': 'FAILED', 'error': st['error'], 'state': str(statef),
                              'note': 'completed steps are kept; rerun apply to resume after fixing the cause'}, indent=2))
            return 1
        save()
        print(json.dumps({'status': 'APPLIED', 'state': str(statef)}, indent=2))
        return 0

    if a.op == 'rollback':
        try:
            for e in reversed(p['entries']):
                key = f"install:{e['id']}"
                s = st['steps'].get(key, {})
                dst = dest_of(e)
                cur = fsha(dst)
                if s.get('removed_stock') and s.get('removed_backup'):
                    rp = dest_of(e, s['removed_stock'])
                    shutil.copy2(s['removed_backup'], rp)
                    os.chown(rp, *e['owner'])
                if e['action'] == 'replace' and s.get('backup'):
                    if cur not in (e['source_sha256'], e['stock_sha256']):
                        raise Stop(f'{dst}: unexpected content; not restoring over it')
                    tmp = dst.with_name('.econ-restore-' + dst.name)
                    shutil.copy2(s['backup'], tmp)
                    os.chown(tmp, *e['owner'])
                    os.replace(tmp, dst)
                    step(key, status='rolled-back', sha256=fsha(dst))
                elif e['action'] == 'new' and cur is not None:
                    if cur != e['source_sha256']:
                        raise Stop(f'{dst}: not our file; not removing')
                    dst.unlink()
                    step(key, status='rolled-back (removed)')
            if any(e['kind'] == 'kernel-module' for e in p['entries']):
                cmd = [os.environ.get('ECON_DEPMOD', 'depmod'), '-b', str(rootfs)]
                cp = resolve_in_root(rootfs, 'etc/depmod.d')
                if cp.is_dir():
                    cmd += ['-C', str(cp)]
                r = subprocess.run(cmd + [kr], capture_output=True, text=True)
                step('rollback-depmod', rc=r.returncode, output=(r.stdout + r.stderr)[-2000:])
                for o in p['initrd']['outputs']:
                    b = backup / 'initrd' / o
                    if b.is_file():
                        shutil.copy2(b, l4t / o)
                step('rollback-initrd', status='restored from backup')
            st['result'] = 'ROLLED-BACK'
        except (Stop, OSError) as x:
            st['result'], st['error'] = 'ROLLBACK-FAILED', str(x)
            save()
            print(json.dumps({'status': 'ROLLBACK-FAILED', 'error': str(x)}))
            return 1
        save()
        print(json.dumps({'status': 'ROLLED-BACK'}))
        return 0
    return 2


# ------------------------------------------------------------------------------------------- verify / status
def verify(a):
    run = a.run.resolve()
    p = json.loads((run / 'reports' / PLAN).read_text())
    st = load_state(run / 'reports' / STATE)
    l4t, rootfs, kr = Path(p['l4t']), Path(p['rootfs']), p['kernel_release']
    mdir = resolve_in_root(rootfs, f'lib/modules/{kr}')
    rows, manifest = [], []

    def row(component, check, status, detail=''):
        rows.append({'component': component, 'check': check, 'status': status, 'detail': str(detail)})

    newest = 0
    for e in p['entries']:
        dst = resolve_in_root(rootfs, e['dest']) if e.get('root', 'rootfs') == 'rootfs' else l4t / e['dest']
        cur, md = fsha(dst), meta(dst)
        src_now = fsha(e['source'])
        ok = cur is not None and cur == e['source_sha256'] == src_now
        own_ok = md and [md['uid'], md['gid']] == e['owner'] and md['mode'] == e['mode']
        row(e['id'], f"present at {e['dest']} with build/package sha256", 'PASS' if ok else 'FAIL',
            f'installed {cur}, source {src_now}' if not ok else cur[:16])
        row(e['id'], f"owner {e['owner'][0]}:{e['owner'][1]} mode {e['mode'][2:]}", 'PASS' if own_ok else 'FAIL', md)
        if e['kind'] == 'kernel-module' and md:
            newest = max(newest, md['mtime'])
        s = st['steps'].get(f"install:{e['id']}", {})
        manifest.append({'id': e['id'], 'component': e.get('component'), 'kind': e['kind'], 'source': e['source'], 'source_sha256': e['source_sha256'],
                         'destination': f"{'rootfs/' if e.get('root', 'rootfs') == 'rootfs' else ''}{e['dest']}",
                         'physical_path': str(dst), 'installed_sha256': cur,
                         'owner': f"{md['uid']}:{md['gid']}" if md else None, 'mode': md['mode'] if md else None,
                         'install_status': ('INSTALLED' if ok and own_ok else 'NOT-INSTALLED') + (f" ({s.get('status')})" if s.get('status') else ''),
                         'replacement': ({'replaces_stock_sha256': e['stock_sha256'], 'backup': s.get('backup'),
                                          'evidence': e.get('replace_evidence'), 'removed_compressed_stock': e.get('remove_stock') or None}
                                         if e['action'] == 'replace' else e['action']),
                         'shadows_lower_priority': e.get('shadowed_by_install') or None,
                         'signed': (e.get('checks') or {}).get('signed')})
        if e['action'] == 'replace':
            b = s.get('backup')
            row(e['id'], 'stock copy backed up for rollback', 'PASS' if b and fsha(b) == e['stock_sha256'] else 'FAIL', b)
        if e['kind'] == 'firmware':
            ev = e.get('request_evidence') or {}
            row(e['id'], 'name requested by driver/DT; sha == customer package', 'PASS' if ev and (ev.get('package_sha256') in (None, cur)) else 'FAIL', ev.get('source'))
    mods = [e for e in p['entries'] if e['kind'] == 'kernel-module']
    if mods:
        dep = mdir / 'modules.dep'
        txt = dep.read_text(errors='replace') if dep.is_file() else ''
        deps = {}
        for line in txt.splitlines():
            if ':' in line:
                k, v = line.split(':', 1)
                deps[k] = v.split()
        fresh = dep.is_file() and dep.stat().st_mtime >= newest
        row('modules.dep', f'regenerated after install (depmod -b, release {kr})', 'PASS' if fresh else 'FAIL',
            st['steps'].get('depmod', {}).get('cmd', ''))
        for f in ('modules.alias', 'modules.symbols', 'modules.dep.bin', 'modules.alias.bin'):
            fp = mdir / f
            if f.endswith('.bin') and os.environ.get('ECON_DEPMOD'):
                continue
            row('modules.dep', f'{f} present and current', 'PASS' if fp.is_file() and fp.stat().st_mtime >= newest else 'FAIL')
        order = p['depmod_search_order']

        def prio(k):
            top = k.split('/')[0]
            top = 'built-in' if top == 'kernel' else top
            return order.index(top) if top in order else len(order)
        known = {}
        for k in sorted(deps, key=prio):   # first (highest-priority) copy wins, as in depmod/modprobe
            known.setdefault(norm(Path(k).name), k)
        for e in mods:
            rel = e['dest'].split(f'lib/modules/{kr}/', 1)[1]
            n = norm(Path(rel).name)
            row(e['id'], 'listed in modules.dep', 'PASS' if rel in deps else 'FAIL', rel)
            row(e['id'], 'resolves to the installed copy (discoverable, not shadowed)', 'PASS' if known.get(n) == rel else 'FAIL', known.get(n))
            unresolved = [d for d in e['checks']['depends'] if norm(d) not in known]
            row(e['id'], 'dependencies resolvable in the target', 'PASS' if not unresolved and rel in deps else 'FAIL',
                f"deps: {' '.join(deps.get(rel, [])) or '-'}" + (f' unresolved {unresolved}' if unresolved else ''))
            copies = [str(x.relative_to(mdir)) for x in mdir.rglob(Path(rel).name.split('.ko')[0] + '.ko*')]
            extra = [c for c in copies if c != rel]
            row(e['id'], 'no conflicting duplicate in an equal/higher-priority dir', 'PASS' if known.get(n) == rel else 'FAIL',
                f'other copies (lower priority, shadowed): {extra}' if extra else 'none')
        mp = shutil.which('modprobe')
        if mp and (mdir / 'modules.dep.bin').is_file() and not os.environ.get('ECON_DEPMOD'):
            for e in mods:
                n = Path(e['dest']).name.split('.ko')[0]
                r = subprocess.run([mp, '-d', str(rootfs), '-S', kr, '--show-depends', n], capture_output=True, text=True)
                hit = e['dest'].split(f'lib/modules/{kr}/', 1)[1] in r.stdout
                row(e['id'], 'modprobe --show-depends (host modprobe on the target rootfs)', 'PASS' if r.returncode == 0 and hit else 'FAIL',
                    (r.stdout + r.stderr).strip().splitlines()[-1:] if r.stdout or r.stderr else '')
        ini = p['initrd']
        s = st['steps'].get('initrd', {})
        for o in ini['outputs']:
            md = meta(l4t / o)
            ok = md and md['mtime'] >= newest and (s.get('rc') == 0 or s.get('status') == 'verified-current')
            row('initrd', f'{o} refreshed after module install ({ini["procedure"]})', 'PASS' if ok else 'FAIL',
                datetime.datetime.fromtimestamp(md['mtime']).isoformat(timespec='seconds') if md else 'missing')
    planned = {e['dest'] for e in mods} | {r for e in mods for r in e.get('remove_stock', [])}
    changed = [k for k, v in p['stock_module_snapshot'].items() if k not in planned and fsha(resolve_in_root(rootfs, k)) != v]
    row('stock modules', f"{len(p['stock_module_snapshot']) - len(planned)} unrelated stock modules unchanged", 'PASS' if not changed else 'FAIL', changed[:10])
    for name, lst in p['preserve'].items():
        bad = [x['path'] for x in lst if fsha(resolve_in_root(rootfs, x['path'])) != x['sha256']]
        row(f'{name} (stock, preserved)', 'unchanged vs. pre-install snapshot', 'PASS' if lst and not bad else 'FAIL',
            ', '.join(x['path'] for x in lst) if not bad else bad)
    status = 'PASS' if all(r['status'] == 'PASS' for r in rows) else 'FAIL'
    out = {'generated': now(), 'l4t': str(l4t), 'rootfs': str(rootfs), 'kernel_release': kr, 'status': status,
           'checks': rows, 'apply_result': st.get('result'), 'apply_error': st.get('error')}
    rep = run / 'reports'
    write_json(rep / 'rootfs_install_verify.json', out)
    write_json(rep / 'rootfs_install_manifest.json', {'generated': now(), 'target_l4t': str(l4t), 'target_rootfs': str(rootfs),
                                                       'l4t_release': p.get('l4t_release'), 'kernel_release': kr, 'entries': manifest,
                                                       'excluded_components': p.get('excluded_components', []),
                                                       'dtbo_activation_mechanisms': p.get('dtbo_activation_mechanisms'),
                                                       'verify_status': status})
    comp = components_evaluate(run)
    mf = json.loads((rep / 'rootfs_install_manifest.json').read_text())
    mf['components'] = {'register': comp['register'], 'status': comp['status'],
                        'required_included': comp['summary']['INCLUDED'],
                        'explicitly_excluded': comp['excluded'],
                        'missing_required': comp['summary']['MISSING'],
                        'pending_compatibility': comp['summary']['PENDING-COMPATIBILITY'],
                        'pending_install': comp['summary']['PENDING-INSTALL'],
                        'not_deployed_installers': comp['summary']['NOT-DEPLOYED'],
                        'blocking': comp['blocking']}
    write_json(rep / 'rootfs_install_manifest.json', mf)
    md = [f'# Rootfs integration verification ({status})', '', f'Target: `{rootfs}` (L4T {p.get("l4t_release")}, kernel {kr})', '',
          '| Component | Check | Result | Detail |', '|---|---|---|---|']
    md += [f"| {r['component']} | {r['check']} | **{r['status']}** | {r['detail'][:160].replace('|', '/')} |" for r in rows]
    if comp['registered']:
        md += ['', f"## Components ({comp['status']}; installed-file checks above are independent of this)", '',
               '| Component | Decision | State | Detail |', '|---|---|---|---|']
        md += [f"| `{r['id']}` | {r['decision']} | **{r['state']}** | {str(r['detail'])[:160].replace('|', '/')} |" for r in comp['components']]
    (rep / 'rootfs_install_verify.md').write_text('\n'.join(md) + '\n')
    for r in rows:
        print(f"{r['status']:5} {r['component']}: {r['check']}" + (f"  [{r['detail'][:200]}]" if r['status'] != 'PASS' else ''))
    print('rootfs install verify:', status)
    return 0 if status == 'PASS' else 1


def status(a):
    run = a.run.resolve()
    p = json.loads((run / 'reports' / PLAN).read_text())
    st = load_state(run / 'reports' / STATE)
    rootfs, l4t = Path(p['rootfs']), Path(p['l4t'])
    out = []
    for e in p['entries']:
        dst = resolve_in_root(rootfs, e['dest']) if e.get('root', 'rootfs') == 'rootfs' else l4t / e['dest']
        cur = fsha(dst)
        out.append({'id': e['id'], 'dest': e['dest'], 'actual': 'installed' if cur == e.get('source_sha256') else
                    'stock' if cur and cur == e.get('stock_sha256') else 'absent' if cur is None else 'UNEXPECTED',
                    'journal': st['steps'].get(f"install:{e['id']}", {}).get('status')})
    print(json.dumps({'result': st.get('result'), 'error': st.get('error'), 'entries': out,
                      'depmod': st['steps'].get('depmod'), 'initrd': {k: v for k, v in st['steps'].get('initrd', {}).items() if k != 'output'}},
                     indent=2, default=str))
    return 0


def apply_cmd(a):
    if not a.authorized:
        sys.exit('apply needs --authorized: only after the user approved modifying this rootfs for this run')
    run = a.run.resolve()
    p = json.loads((run / 'reports' / PLAN).read_text())
    if p['status'] != 'READY':
        sys.exit(f"plan is {p['status']}: {p['problems']}")
    loc = locate(a.cwd, a.bsp or p['l4t'])
    if loc['status'] != 'FOUND' or loc['bsp']['rootfs'] != p['rootfs'] or loc['bsp']['kernel_release'] != p['kernel_release']:
        sys.exit('target changed since planning (BSP/rootfs/kernel release); re-run plan')
    for e in p['entries']:
        if fsha(e['source']) != e['source_sha256']:
            sys.exit(f"{e['id']}: source artifact changed since planning; re-run plan")
    st = load_state(run / 'reports' / STATE)
    st['authorized'] = {'time': now(), 'rootfs': p['rootfs'], 'by': 'user confirmation in the session'}
    write_json(run / 'reports' / STATE, st)
    rc = run_worker(a, 'apply')
    if rc in (4, 5):
        return rc
    v = verify(a)
    return rc or v


def rollback_cmd(a):
    if not a.authorized:
        sys.exit('rollback needs --authorized (user approval)')
    return run_worker(a, 'rollback')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)

    def common(x):
        x.add_argument('--run', type=Path, required=True)
        x.add_argument('--cwd', type=Path, help='working directory to discover the BSP from (default: actual cwd)')
        x.add_argument('--bsp', type=Path, help='explicit Linux_for_Tegra (user-supplied)')
    x = s.add_parser('plan')
    common(x)
    x.add_argument('--module', action='append', default=[], help='built .ko (build output, not a copy)')
    x.add_argument('--module-dest', action='append', default=[], help='NAME=<dir or path under lib/modules/<krel>>')
    x.add_argument('--replace', action='append', default=[], help='MODULE=EVIDENCE: allow replacing that stock module')
    x.add_argument('--replace-any', action='append', default=[], help='firmware:<name> / dtbo:<name> allowed to overwrite')
    x.add_argument('--preserve', action='append', default=[], help='stock module that must stay unchanged (e.g. capture-ivc)')
    x.add_argument('--firmware', action='append', default=[], help='firmware file from the customer package')
    x.add_argument('--fw-evidence', type=Path, help='fw_tool discovery json (default <run>/reports/firmware_discovery.json)')
    x.add_argument('--dtbo', action='append', default=[], help='built DTBO')
    x.add_argument('--userspace', action='append', default=[], help='SRC=DEST[:MODE] userspace file (lib, ISP tuning, app, script)')
    x.add_argument('--no-l4t-dtb', action='store_true', help='do not also place DTBOs in Linux_for_Tegra/kernel/dtb')
    x.add_argument('--evidence', action='append', type=Path, help='verify_modules / modversions json (default: run reports)')
    x.add_argument('--excluded', action='append', default=[], help='"<component>=<reason>" not installed (kept visible)')
    x.add_argument('--owner', default='0:0', help='uid:gid for rootfs files (default root)')
    x.add_argument('--replan', action='store_true', help='re-plan although files of the current plan are installed')
    x.add_argument('--extend', action='store_true', help='add new entries to the existing (possibly applied) plan; existing entries kept')
    x.add_argument('--extlinux-overlay', action='append', default=[], metavar='DTBO',
                   help="user's choice: add /boot/DTBO to the DEFAULT label's OVERLAYS in extlinux.conf (backup kept)")
    x.add_argument('--extlinux-fdt', metavar='DTB_FILE',
                   help="board DTB (kernel/dtb name, the board conf's DTB_FILE): adds FDT /boot/dtb/kernel_<DTB_FILE> to the "
                        'DEFAULT label when it has none (required with --extlinux-overlay then)')
    x.add_argument('--no-isp', action='store_true', help='do not auto-add the registered misc/*.isp tuning files')
    x.set_defaults(fn=plan)
    for name, fn in (('apply', apply_cmd), ('rollback', rollback_cmd)):
        x = s.add_parser(name)
        common(x)
        x.add_argument('--authorized', action='store_true')
        x.set_defaults(fn=fn)
    for name, fn in (('verify', verify), ('status', status)):
        x = s.add_parser(name)
        common(x)
        x.set_defaults(fn=fn)
    x = s.add_parser('_worker')
    x.add_argument('--op', required=True)
    x.add_argument('--plan', required=True)
    x.add_argument('--state', required=True)
    x.add_argument('--uid', required=True)
    x.add_argument('--gid', required=True)
    x.set_defaults(fn=worker)
    a = ap.parse_args()
    rc = a.fn(a)
    sys.exit(rc or 0)


if __name__ == '__main__':
    main()
