#!/usr/bin/env python3
"""Build the customer release ZIP of iyzu-jetpack-migration (maintainers only; tools/ is not shipped).

Checks: VERSION == metadata.version of both SKILL.md files == top CHANGELOG entry; required release
files present; frontmatter valid (name, description <= 1024 chars, license); tests pass; no personal or
internal paths in shipped text files. Then stages
    iyzu-jetpack-migration/        (one skill, driver workflow included; without tools/ and caches)
writes iyzu-jetpack-migration/MANIFEST.sha256, a deterministic ZIP and its .sha256. Never overwrites.

Usage: python3 tools/build_release.py [--out DIR] [--skip-tests] [--integration]
"""
import argparse, hashlib, os, re, shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
OLD_DRIVER_SKILL = 'econ-driver-porting-skill'   # merged into this skill in 1.0.0
REQUIRED = ['SKILL.md', 'README.md', 'LICENSE.txt', 'NOTICE', 'THIRD_PARTY_NOTICES.md', 'CHANGELOG.md', 'VERSION',
            'scripts/porting.py', 'references/driver-reference-map.yaml', 'references/02-driver-porting.md']
EXCLUDE_DIRS = {'__pycache__', '.git', 'tools', '.pytest_cache', 'dist'}
EXCLUDE_FILES = re.compile(r'(\.pyc|\.pyo|~|\.swp|\.orig|\.rej)$|^\.DS_Store$')
BAD = re.compile(r'/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|rvs01|econ_main|agentic_skills|/tmp/claude|@e-consystems\.com')
TEXT = {'.md', '.py', '.sh', '.yaml', '.yml', '.json', '.txt', ''}
FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def die(msg):
    sys.exit(f'RELEASE BLOCKED: {msg}')


def frontmatter(md):
    m = re.search(r'^---\n(.*?)\n---', md.read_text(), re.S)
    if not m:
        die(f'{md}: no frontmatter')
    return yaml.safe_load(m[1])


def check_metadata():
    version = (ROOT / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        die(f'VERSION "{version}" is not MAJOR.MINOR.PATCH')
    for f in REQUIRED:
        if not (ROOT / f).is_file():
            die(f'missing {f}')
    if (ROOT / OLD_DRIVER_SKILL).exists():
        die(f'{OLD_DRIVER_SKILL}/ still inside the skill; it is merged, remove it')
    for md in (ROOT / 'SKILL.md',):
        fm = frontmatter(md)
        for k in ('name', 'description', 'license', 'metadata'):
            if not fm.get(k):
                die(f'{md.relative_to(ROOT)}: frontmatter lacks {k}')
        if len(fm['description']) > 1024:
            die(f'{md.relative_to(ROOT)}: description {len(fm["description"])} > 1024 chars')
        if str(fm['metadata'].get('version')) != version:
            die(f'{md.relative_to(ROOT)}: metadata.version {fm["metadata"].get("version")} != VERSION {version}')
    top = re.search(r'^## \[(\d+\.\d+\.\d+)\]', (ROOT / 'CHANGELOG.md').read_text(), re.M)
    if not top or top[1] != version:
        die(f'CHANGELOG.md top entry {top and top[1]} != VERSION {version}')
    if version not in (ROOT / 'NOTICE').read_text():
        die('NOTICE does not name the version')
    lic = str(frontmatter(ROOT / 'SKILL.md')['license'])
    if 'Apache' in lic and 'Apache License' not in (ROOT / 'LICENSE.txt').read_text()[:200]:
        die('SKILL.md says Apache but LICENSE.txt is not the Apache License text')
    if frontmatter(ROOT / 'SKILL.md')['name'] != ROOT.name:
        die(f'SKILL.md name {frontmatter(ROOT / "SKILL.md")["name"]} != directory {ROOT.name}')
    return version


def copy_tree(src, dst):
    for dp, dns, fns in os.walk(src):
        rel = Path(dp).relative_to(src)
        dns[:] = sorted(d for d in dns if d not in EXCLUDE_DIRS)
        for fn in sorted(fns):
            if EXCLUDE_FILES.search(fn):
                continue
            s = Path(dp) / fn
            if s.is_symlink():
                die(f'symlink in release: {s.relative_to(ROOT)}')
            d = dst / rel / fn
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)


def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', default=str(Path.home() / 'econ-skill-releases'))
    ap.add_argument('--skip-tests', action='store_true')
    ap.add_argument('--integration', action='store_true', help='also run integration tests')
    a = ap.parse_args()

    version = check_metadata()
    out = Path(a.out).expanduser().resolve()
    zpath = out / f'iyzu-jetpack-migration-v{version}.zip'
    if zpath.exists():
        die(f'{zpath} exists; bump VERSION (and CHANGELOG/SKILL.md) or move the old file away')

    if not a.skip_tests:
        cmd = [sys.executable, str(ROOT / 'tests/run_tests.py')] + (['--integration'] if a.integration else [])
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        last = (r.stdout.strip().splitlines() or [''])[-1]
        print(f'tests: {last}')
        if r.returncode or '"FAIL": 0' not in last:
            die('tests failed:\n' + r.stdout[-3000:] + r.stderr[-2000:])

    with tempfile.TemporaryDirectory() as td:
        stage = Path(td)
        pkg = stage / ROOT.name
        copy_tree(ROOT, pkg)

        files = sorted(p for p in stage.rglob('*') if p.is_file())
        hits = [f'{p.relative_to(stage)}: {m[0]}' for p in files if p.suffix in TEXT
                for m in [BAD.search(p.read_text(errors='replace'))] if m]
        if hits:
            die('personal/internal paths in shipped files:\n  ' + '\n  '.join(hits))

        manifest = ''.join(f'{sha256(p)}  {p.relative_to(stage)}\n' for p in files)
        (pkg / 'MANIFEST.sha256').write_text(manifest)
        files = sorted(p for p in stage.rglob('*') if p.is_file())

        out.mkdir(parents=True, exist_ok=True)
        tmpz = zpath.with_suffix('.zip.part')
        with zipfile.ZipFile(tmpz, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for p in files:
                zi = zipfile.ZipInfo(str(p.relative_to(stage)), FIXED_TIME)
                zi.external_attr = (0o755 if os.access(p, os.X_OK) else 0o644) << 16
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, p.read_bytes())
        tmpz.rename(zpath)

    digest = sha256(zpath)
    (out / f'{zpath.name}.sha256').write_text(f'{digest}  {zpath.name}\n')
    print(f'version: {version}\nfiles:   {len(files)}\nzip:     {zpath} ({zpath.stat().st_size // 1024} KiB)\nsha256:  {digest}')


if __name__ == '__main__':
    main()
