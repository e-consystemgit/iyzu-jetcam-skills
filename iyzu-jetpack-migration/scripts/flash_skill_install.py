#!/usr/bin/env python3
"""Install a COMPLETE local copy of the flashing-skill bundle (default NVIDIA jetson-flash-image) with the bundle's
OWN documented setup procedure (`setup.sh --workspace <ws>`, which copies skills/ context/ references/ into
<ws>/.claude), only after the user's explicit authorization, then revalidate it in this session.

    flash_skill_install.py --run <run> --bundle <bundle-root> [--workspace <ws>] --authorized --by "<user's words>"

Refuses: no --authorized/--by; bundle not complete or setup.sh without --workspace; <ws>/.claude already exists
(nothing is overwritten; the bundle's --force is never passed). Checks that ~/.claude/skills is byte-identical
afterwards and that only <ws>/.claude was added. Writes <run>/reports/flash_skill_install.json.
Offers come from `deliver.py flash-check` (install_offer). This script never flashes and never enters recovery mode.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deps  # noqa: E402
from common import workspace_root, write_json  # noqa: E402
from deliver import flash_check, now  # noqa: E402


def tree_digest(root):
    root = Path(root)
    if not root.is_dir():
        return {}
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink()
                                       else 'link:' + os.readlink(p) if p.is_symlink() else 'dir')
            for p in sorted(root.rglob('*'))}


def install(a):
    """Install a complete local skill bundle with ITS OWN documented setup procedure, after the user's authorization.
    Never overwrites: refused when <workspace>/.claude exists; the bundle's --force is never passed."""
    run, ws, bundle = a.run.resolve(), workspace_root(a.workspace), a.bundle.resolve()
    rec = {'time': now(), 'bundle': str(bundle), 'workspace': str(ws), 'by': a.by}
    if not a.authorized or not a.by:
        sys.exit("install-flash-skill needs --authorized and --by (the user's instruction): nothing installed")
    b = [x for x in deps.find_bundles(a.flash_skill, [bundle.parent], depth=1) if Path(x['path']).resolve() == bundle]
    if not b or not b[0]['complete'] or not b[0]['setup_documents_workspace']:
        sys.exit(f'{bundle}: not a complete {a.flash_skill} bundle with a documented setup.sh --workspace: nothing installed')
    target = ws / '.claude'
    if target.exists() or target.is_symlink():
        st = flash_check(run, a.flash_skill, (), None, None, ws)
        rec.update(status='REFUSED-TARGET-EXISTS', revalidation=st['status'])
        write_json(run / 'reports/flash_skill_install.json', rec)
        sys.exit(f'{target} already exists: not overwritten (revalidation: {st["status"]}). '
                 'Install elsewhere with --workspace, or ask the user to resolve it.')
    guard = {'home_skills': Path.home() / '.claude/skills', 'workspace_top': ws}
    before = {k: tree_digest(v) if k == 'home_skills' else sorted(os.listdir(v)) for k, v in guard.items()}
    cmd = ['bash', str(bundle / 'setup.sh'), '--workspace', str(ws)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    after = {k: tree_digest(v) if k == 'home_skills' else sorted(os.listdir(v)) for k, v in guard.items()}
    rec.update(command=' '.join(cmd), exit=p.returncode, output=(p.stdout + p.stderr)[-2000:],
               home_skills_unchanged=before['home_skills'] == after['home_skills'],
               workspace_added=sorted(set(after['workspace_top']) - set(before['workspace_top'])),
               workspace_removed=sorted(set(before['workspace_top']) - set(after['workspace_top'])))
    st = flash_check(run, a.flash_skill, (), None, None, ws)
    mine = [c for c in st['candidates'] if Path(c['path']).resolve().is_relative_to(target.resolve())]
    rec.update(revalidation=st['status'], installed_skill=mine[0] if mine else None,
               status='INSTALLED' if p.returncode == 0 and mine and mine[0]['complete'] and rec['home_skills_unchanged']
               and rec['workspace_added'] == ['.claude'] and not rec['workspace_removed'] else 'FAILED')
    write_json(run / 'reports/flash_skill_install.json', rec)
    print(json.dumps({k: rec[k] for k in ('status', 'command', 'exit', 'home_skills_unchanged', 'workspace_added',
                                          'revalidation')}, indent=2))
    return 0 if rec['status'] == 'INSTALLED' else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True)
    ap.add_argument('--bundle', type=Path, required=True, help='bundle root (from flash-check install_offer)')
    ap.add_argument('--workspace', type=Path)
    ap.add_argument('--flash-skill', default=deps.DEFAULT_FLASH_SKILL)
    ap.add_argument('--authorized', action='store_true')
    ap.add_argument('--by', help="the user's authorization + date")
    sys.exit(install(ap.parse_args()) or 0)


if __name__ == '__main__':
    main()
