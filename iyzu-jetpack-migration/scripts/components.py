#!/usr/bin/env python3
"""Per-run component register: which package components this run includes or explicitly excludes, and
the state of each one. Lives in <run>/components.json, so a decision applies to that run only: other runs,
other packages and the skill defaults are never affected.

init     build/refresh the register from reports/package_inventory.json (pkg_discover.py) and, if present,
         reports/rootfs_install_plan.json. New components default to decision "required". Existing
         decisions are never dropped or changed by a refresh.
exclude  --component ID --reason TEXT --by WHO : explicit exclusion (reason and decider are mandatory;
         recorded with a timestamp and kept in the history). Only components in the register.
include  --component ID [--by WHO]            : revert to "required".
isp-select --component isp-tuning:<name> --by WHO | --clear : the user's choice of which shipped ISP file is ALSO
         installed as camera_overrides.isp (board decision, e.g. per platform). Never made by the skill.
status   classify every component (read-only; also used by rootfs_install.py and flash_plan.py):
           INCLUDED               required, installed and verified in the target rootfs (rootfs_install manifest)
           EXCLUDED               explicitly excluded for this run (never a blocker, never installed)
           MISSING                required, but the package has no source for it
           PENDING-COMPATIBILITY  required, source present, target compatibility not proven
                                  (userspace_abi.py not COMPATIBLE, ISP tuning / app / runtime script not validated)
           PENDING-INSTALL        required, compatible/built, not (yet) installed and verified
           NOT-DEPLOYED           customer installer scripts: reviewed, never executed; rootfs_install.py does the work
         blocking = MISSING + PENDING-*; EXCLUDED and NOT-DEPLOYED are not blockers.

Component ids: <category>:<file name>, categories: kernel-module, device-tree, firmware, library,
isp-tuning, application, runtime-script, installer-script.
"""
import argparse
import datetime
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import relocate_path, write_json  # noqa: E402

REG = 'components.json'
ISP_SETTINGS_DIR = 'var/nvidia/nvcam/settings'   # NVIDIA camera stack settings dir (rootfs-relative); names kept
ISP_ACTIVE_NAME = 'camera_overrides.isp'         # the override file NVIDIA's camera core loads
BLOCKING = ('MISSING', 'PENDING-COMPATIBILITY', 'PENDING-INSTALL')
CATEGORIES = ('kernel-module', 'device-tree', 'firmware', 'library', 'isp-tuning', 'application',
              'runtime-script', 'installer-script', 'userspace-file')


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def jload(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def load(run):
    return jload(Path(run) / REG) or {'schema': 1, 'components': {}, 'history': []}


def discovered(run):
    """component id -> {category, source} from the run's own reports."""
    run = Path(run)
    out = {}
    inv = jload(run / 'reports/package_inventory.json') or {}
    root = inv.get('package_root')
    root = relocate_path(root, run) if root else None

    def src(rel):
        return str(Path(root) / rel) if root else rel
    for f in inv.get('firmware_files', []):
        out[f'firmware:{Path(f["path"]).name}'] = {'category': 'firmware', 'source': src(f['path'])}
    for name in inv.get('firmware_missing', []):
        out.setdefault(f'firmware:{Path(name).name}', {'category': 'firmware', 'source': None})
    # ISP tuning: only *.isp directly inside <package>/misc/ (looked up on disk; inventory field as fallback).
    # None => optional component absent: nothing registered, nothing missing/pending/blocking.
    misc = Path(root) / 'misc' if root else None
    isp = sorted(str(p.relative_to(root)) for p in misc.iterdir() if p.is_file() and p.suffix.lower() == '.isp') \
        if misc and misc.is_dir() else inv.get('isp_tuning_misc', [])
    for f in isp:
        out[f'isp-tuning:{Path(f).name}'] = {'category': 'isp-tuning', 'source': src(f), 'dest': f'{ISP_SETTINGS_DIR}/{Path(f).name}'}
    for f in inv.get('libraries', []):
        p = f['path'] if isinstance(f, dict) else f
        out[f'library:{Path(p).name}'] = {'category': 'library', 'source': src(p)}
    for f in inv.get('applications', []):
        out[f'application:{Path(f).name}'] = {'category': 'application', 'source': src(f)}
    for f in inv.get('scripts', []):
        cat = 'installer-script' if re.search(r'install', Path(f).name, re.I) else 'runtime-script'
        out[f'{cat}:{Path(f).name}'] = {'category': cat, 'source': src(f)}
    plan = jload(run / 'reports/rootfs_install_plan.json') or {}
    for e in plan.get('entries', []):
        cid = entry_component(e)
        out.setdefault(cid, {'category': cid.split(':', 1)[0], 'source': e.get('source')})
    return out


def entry_component(e):
    """rootfs_install plan/manifest entry -> component id."""
    if e.get('component'):
        return e['component']
    kind, name = e.get('kind'), Path(e.get('source') or e['id'].split(':', 1)[-1].split('@')[0]).name
    return {'kernel-module': 'kernel-module', 'firmware': 'firmware', 'device-tree': 'device-tree'}.get(kind, 'userspace-file') + ':' + name


def init(a):
    run = a.run.resolve()
    reg = load(run)
    reg['run'] = str(run)
    found = discovered(run)
    added = []
    for cid, info in found.items():
        c = reg['components'].get(cid)
        if c is None:
            reg['components'][cid] = dict(info, decision='required', reason=None, decided_by=None, decided_at=None)
            added.append(cid)
        else:
            c.update({k: v for k, v in info.items() if v})
    isp = [c for c in found if c.startswith('isp-tuning:')]
    reg['notes'] = {'isp_tuning': (f'{len(isp)} ISP tuning file(s) in package misc/ -> {ISP_SETTINGS_DIR}/' if isp else
                                   'no *.isp in package misc/: ISP tuning integration skipped (optional component, not missing)')}
    reg['updated'] = now()
    write_json(run / REG, reg)
    print(json.dumps({'register': str(run / REG), 'components': len(reg['components']), 'added': added,
                      'notes': reg['notes']}, indent=2))


def decide(a, decision):
    run = a.run.resolve()
    reg = load(run)
    if a.component not in reg['components']:
        sys.exit(f'{a.component}: not in this run\'s register ({run / REG}); run "components.py init" first. '
                 f'Known: {sorted(reg["components"])}')
    if decision == 'excluded' and (not a.reason or not a.reason.strip() or not a.by):
        sys.exit('exclude needs --reason and --by (an exclusion is an explicit, recorded decision)')
    c = reg['components'][a.component]
    reg['history'].append({'time': now(), 'component': a.component, 'from': c['decision'], 'to': decision,
                           'reason': a.reason, 'by': a.by})
    c.update(decision=decision, reason=a.reason if decision == 'excluded' else None, decided_by=a.by, decided_at=now())
    reg['updated'] = now()
    write_json(run / REG, reg)
    print(json.dumps({a.component: c}, indent=2))


def isp_select(a):
    run = a.run.resolve()
    reg = load(run)
    if a.clear:
        prev = reg.pop('isp_active', None)
        reg['history'].append({'time': now(), 'isp_active': None, 'previous': prev, 'by': a.by})
    else:
        c = reg['components'].get(a.component)
        if not c or c['category'] != 'isp-tuning':
            sys.exit(f'{a.component}: not an isp-tuning component of this run '
                     f"({sorted(k for k, v in reg['components'].items() if v['category'] == 'isp-tuning')})")
        if c['decision'] != 'required':
            sys.exit(f'{a.component} is excluded for this run; include it first')
        if not a.by:
            sys.exit('isp-select needs --by (the user\'s instruction): the active override is a board decision')
        reg['isp_active'] = {'component': a.component, 'installed_as': f'{ISP_SETTINGS_DIR}/{ISP_ACTIVE_NAME}',
                             'by': a.by, 'time': now()}
        reg['history'].append({'time': now(), 'isp_active': a.component, 'by': a.by})
    reg['updated'] = now()
    write_json(run / REG, reg)
    print(json.dumps({'isp_active': reg.get('isp_active')}, indent=2))


def evaluate(run):
    """-> {'components': [...], 'summary': {...}, 'blocking': [...], 'excluded': [...]} for one run (read-only)."""
    run = Path(run)
    reg = load(run)
    man = jload(run / 'reports/rootfs_install_manifest.json') or {}
    plan = jload(run / 'reports/rootfs_install_plan.json') or {}
    installed = {}
    for e in man.get('entries', []):
        installed.setdefault(entry_component(e), []).append(str(e.get('install_status', '')).startswith('INSTALLED'))
    planned = {entry_component(e) for e in plan.get('entries', [])}
    abi = {}
    for r in (jload(run / 'reports/userspace_abi.json') or {}).get('results', []):
        abi[Path(r['file']).name] = r.get('status')
    rows = []
    for cid, c in sorted(reg['components'].items()):
        cat, name = c['category'], cid.split(':', 1)[1]
        r = {'id': cid, 'category': cat, 'decision': c['decision'], 'source': c.get('source')}
        if c['decision'] == 'excluded':
            r.update(state='EXCLUDED', detail=f"{c['reason']} (by {c['decided_by']}, {c['decided_at']})")
        elif installed.get(cid) and all(installed[cid]):
            r.update(state='INCLUDED', detail='installed + verified (rootfs_install_manifest.json)')
        elif cat == 'installer-script':
            r.update(state='NOT-DEPLOYED', detail='customer installer: reviewed, never executed; rootfs_install.py installs the artifacts')
        elif not c.get('source') or (Path(c['source']).is_absolute() and not Path(c['source']).exists()):
            r.update(state='MISSING', detail='required, no source in the package / build output')
        elif cat == 'library' and abi.get(name) != 'COMPATIBLE':
            r.update(state='PENDING-COMPATIBILITY', detail=f"userspace_abi.py: {abi.get(name) or 'not run'}")
        elif cat in ('application', 'runtime-script') and cid not in planned:
            r.update(state='PENDING-COMPATIBILITY', detail={'application': 'needs a target-release build',
                                                            'runtime-script': 'needs review for the target + user approval'}[cat])
        else:
            r.update(state='PENDING-INSTALL', detail='planned' if cid in planned else 'not in the rootfs_install plan')
        rows.append(r)
    summ = {s: [r['id'] for r in rows if r['state'] == s] for s in
            ('INCLUDED', 'EXCLUDED', 'MISSING', 'PENDING-COMPATIBILITY', 'PENDING-INSTALL', 'NOT-DEPLOYED')}
    blocking = [r['id'] for r in rows if r['state'] in BLOCKING]
    return {'run': str(run), 'register': str(run / REG), 'registered': bool(reg['components']), 'components': rows,
            'isp_active': reg.get('isp_active') or ('none selected: shipped .isp files are installed but not active'
                                                     if any(r['category'] == 'isp-tuning' and r['state'] != 'EXCLUDED' for r in rows) else None),
            'summary': summ, 'blocking': blocking, 'excluded': [{'id': r['id'], 'reason': r['detail']} for r in rows if r['state'] == 'EXCLUDED'],
            'status': 'COMPLETE' if reg['components'] and not blocking else 'INCOMPLETE' if reg['components'] else 'NO-REGISTER'}


def excluded_ids(run):
    reg = load(run)
    return {cid: c for cid, c in reg['components'].items() if c['decision'] == 'excluded'}


def status(a):
    out = evaluate(a.run.resolve())
    if a.json:
        write_json(a.json, out)
    if a.md:
        md = [f"# Components ({out['status']})", '', '| Component | Category | Decision | State | Detail |', '|---|---|---|---|---|']
        md += [f"| `{r['id']}` | {r['category']} | {r['decision']} | **{r['state']}** | {str(r['detail']).replace('|', '/')} |" for r in out['components']]
        Path(a.md).write_text('\n'.join(md) + '\n')
    print(json.dumps({'status': out['status'], 'summary': out['summary'], 'blocking': out['blocking']}, indent=2))
    sys.exit(0 if out['status'] == 'COMPLETE' else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)
    x = s.add_parser('init')
    x.add_argument('--run', type=Path, required=True)
    x.set_defaults(fn=init)
    for name, dec in (('exclude', 'excluded'), ('include', 'required')):
        x = s.add_parser(name)
        x.add_argument('--run', type=Path, required=True)
        x.add_argument('--component', required=True)
        x.add_argument('--reason')
        x.add_argument('--by', help='who decided (e.g. "user 2026-12-09")')
        x.set_defaults(fn=lambda a, d=dec: decide(a, d))
    x = s.add_parser('isp-select')
    x.add_argument('--run', type=Path, required=True)
    x.add_argument('--component')
    x.add_argument('--clear', action='store_true')
    x.add_argument('--by')
    x.set_defaults(fn=isp_select)
    x = s.add_parser('status')
    x.add_argument('--run', type=Path, required=True)
    x.add_argument('--json', type=Path)
    x.add_argument('--md', type=Path)
    x.set_defaults(fn=status)
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
