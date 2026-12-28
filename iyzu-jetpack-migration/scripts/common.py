"""Shared helpers for iyzu-jetpack-migration scripts (stdlib + PyYAML)."""
import hashlib
import json
import re
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
REF_MAP = SKILL_DIR / 'reference-map.yaml'


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def md5(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def load_reference_map():
    try:
        import yaml
    except ImportError as e:  # pragma: no cover
        raise SystemExit('PyYAML is required to read reference-map.yaml') from e
    return yaml.safe_load(REF_MAP.read_text())


def l4t_from_release_file(path):
    path = Path(path)
    if not path.is_file():
        return None
    m = re.search(r'#\s*R(\d+)\s*\(release\),\s*REVISION:\s*([\d.]+)', path.read_text(errors='replace'))
    return f'{m[1]}.{m[2]}' if m else None


def elf_arch(path):
    """Return ELF machine name for a file, or None if not ELF."""
    with open(path, 'rb') as f:
        hdr = f.read(20)
    if hdr[:4] != b'\x7fELF':
        return None
    little = hdr[5] == 1
    mach = int.from_bytes(hdr[18:20], 'little' if little else 'big')
    return {183: 'aarch64', 62: 'x86_64', 40: 'arm', 3: 'i386'}.get(mach, f'machine-{mach}')


# ---- unified diff parsing ---------------------------------------------------------------

class Hunk:
    def __init__(self, header, old_start, old_len, new_start, new_len, lines):
        self.header, self.old_start, self.old_len = header, old_start, old_len
        self.new_start, self.new_len, self.lines = new_start, new_len, lines

    @property
    def added(self):
        return [l[1:] for l in self.lines if l.startswith('+')]

    @property
    def removed(self):
        return [l[1:] for l in self.lines if l.startswith('-')]

    @property
    def old_text(self):
        return [l[1:] for l in self.lines if l[:1] in (' ', '-')]

    @property
    def new_text(self):
        return [l[1:] for l in self.lines if l[:1] in (' ', '+')]

    def text(self):
        return self.header + '\n' + '\n'.join(self.lines) + '\n'


class FilePatch:
    def __init__(self, old, new, preamble):
        self.old, self.new, self.preamble, self.hunks = old, new, preamble, []

    @property
    def path(self):
        p = self.new if self.new != '/dev/null' else self.old
        return p[2:] if p.startswith(('a/', 'b/')) else p

    @property
    def is_new(self):
        return self.old == '/dev/null' or any(l.startswith('new file mode') for l in self.preamble)

    @property
    def is_deleted(self):
        return self.new == '/dev/null'

    def text(self, hunks=None):
        hs = self.hunks if hunks is None else hunks
        out = '\n'.join(self.preamble) + '\n' if self.preamble else ''
        out += f'--- {self.old}\n+++ {self.new}\n'
        return out + ''.join(h.text() for h in hs)


HUNK_RE = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def parse_patch(text):
    files, pre, cur = [], [], None
    lines = text.split('\n')
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('diff --git') or (line.startswith('--- ') and i + 1 < len(lines) and lines[i + 1].startswith('+++ ')):
            if line.startswith('diff --git'):
                pre = [line]
                i += 1
                while i < len(lines) and not lines[i].startswith('--- ') and not lines[i].startswith('diff --git'):
                    pre.append(lines[i])
                    i += 1
                if i >= len(lines) or lines[i].startswith('diff --git'):
                    # mode-only or binary change
                    m = re.match(r'diff --git (\S+) (\S+)', pre[0])
                    fp = FilePatch(m[1], m[2], pre)
                    files.append(fp)
                    continue
            old = lines[i][4:].split('\t')[0].strip()
            new = lines[i + 1][4:].split('\t')[0].strip()
            cur = FilePatch(old, new, pre)
            files.append(cur)
            pre = []
            i += 2
            continue
        m = HUNK_RE.match(line)
        if m and cur is not None:
            ol = int(m[2]) if m[2] is not None else 1
            nl = int(m[4]) if m[4] is not None else 1
            body, o, n = [], 0, 0
            i += 1
            while i < len(lines) and (o < ol or n < nl):
                l = lines[i]
                if l.startswith('\\'):
                    i += 1
                    continue
                tag = l[:1] if l else ' '
                if l == '':
                    l = ' '
                if tag == ' ':
                    o += 1; n += 1
                elif tag == '-':
                    o += 1
                elif tag == '+':
                    n += 1
                else:
                    break
                body.append(l)
                i += 1
            while i < len(lines) and lines[i].startswith('\\'):
                i += 1
            cur.hunks.append(Hunk(line, int(m[1]), ol, int(m[3]), nl, body))
            continue
        i += 1
    return files


def normalized_patch(text):
    """Patch text without index lines and hunk line numbers, for content comparison."""
    out = []
    for l in text.split('\n'):
        if l.startswith('index '):
            continue
        if l.startswith('@@'):
            m = re.match(r'^@@[^@]*@@(.*)$', l)
            l = '@@' + (m[1] if m else '')
        out.append(l.rstrip())
    return '\n'.join(out).strip() + '\n'


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2) + '\n')


# ---- workspace, relocation and dynamic BSP discovery ---------------------------------------
import os  # noqa: E402

DEFAULT_WORKSPACE = Path.home() / 'econ-porting-workspace'
WORKSPACE_SUBDIRS = ('bsps', 'packages', 'oot_references', 'staging', 'reports', 'test_fixtures', 'toolchains')


def workspace_root(arg=None):
    """Workspace precedence: explicit argument > $ECON_PORTING_WORKSPACE > ~/econ-porting-workspace."""
    return Path(arg or os.environ.get('ECON_PORTING_WORKSPACE') or DEFAULT_WORKSPACE).expanduser().resolve()


def relocations(run):
    """Old->new path prefixes recorded by `stage.py relocate` (a run dir or BSP that was moved)."""
    f = Path(run) / 'relocation.json'
    return json.loads(f.read_text()).get('prefixes', {}) if f.is_file() else {}


def relocate_path(path, run):
    s = str(path)
    for old, new in sorted(relocations(run).items(), key=lambda kv: -len(kv[0])):
        if s == old or s.startswith(old.rstrip('/') + '/'):
            return Path(new + s[len(old):])
    return Path(s)


def find_l4t_root(path):
    """Linux_for_Tegra root from Linux_for_Tegra, Linux_for_Tegra/source or deeper. Never by version name."""
    p = Path(path).resolve()
    for cand in [p] + list(p.parents)[:4]:
        if cand.name == 'Linux_for_Tegra' and ((cand / 'source').is_dir() or (cand / 'flash.sh').is_file()):
            return cand
    raise ValueError(f'No Linux_for_Tegra root found from {path}')


def kernel_makefile_version(mk):
    mk = Path(mk)
    if not mk.is_file():
        return None
    vals = dict(re.findall(r'^(VERSION|PATCHLEVEL|SUBLEVEL|EXTRAVERSION)\s*=\s*(\S*)\s*$', mk.read_text(errors='replace'), re.M))
    if not all(k in vals for k in ('VERSION', 'PATCHLEVEL', 'SUBLEVEL')):
        return None
    return f"{vals['VERSION']}.{vals['PATCHLEVEL']}.{vals['SUBLEVEL']}{vals.get('EXTRAVERSION', '')}"


def kernel_source_candidates(source):
    """All kernel source dirs under <source>/kernel (kernel-jammy-src, kernel-noble, ... — names not assumed)."""
    source = Path(source)
    env = source / 'kernel_src_build_env.sh'
    named = None
    if env.is_file():
        m = re.search(r'^KERNEL_SRC_DIR="?([^"\n]+)"?', env.read_text(errors='replace'), re.M)
        named = m and m[1]
    cands = sorted(p.parent for p in (source / 'kernel').glob('*/Makefile') if kernel_makefile_version(p))
    return named, cands


def kernel_output_candidates(source, ksrc):
    """Dirs containing include/config/kernel.release: in-tree build, O= dirs under source/ (searched, not assumed)."""
    out = []
    for cand in [ksrc] + sorted(Path(source).glob('*/')) + sorted(Path(source).glob('kernel/*/')) + sorted(Path(source).glob('*/*/')):
        if cand and (Path(cand) / 'include/config/kernel.release').is_file() and Path(cand) not in out:
            out.append(Path(cand))
    return out


def toolchain_candidates(*roots):
    """CROSS_COMPILE prefixes (<...>/bin/<triple>-) for aarch64 gcc under the given roots, ~/x-tools and $CROSS_COMPILE."""
    found = []
    pats = ('x-tools/*/bin/aarch64*-gcc', '*/x-tools/*/bin/aarch64*-gcc', 'toolchains/*/bin/aarch64*-gcc',
            'toolchains/*/*/bin/aarch64*-gcc', 'toolchains/x-tools/*/bin/aarch64*-gcc')
    for root in [r for r in roots if r] + [Path.home()]:
        for pat in pats:
            for g in sorted(Path(root).glob(pat)):
                pref = str(g)[:-3]
                if pref not in found:
                    found.append(pref)
    if os.environ.get('CROSS_COMPILE') and os.environ['CROSS_COMPILE'] not in found:
        found.append(os.environ['CROSS_COMPILE'])
    return found


# ---- kernel module metadata (pure Python; no host modinfo needed) ------------------------------
MODULE_SIG_MAGIC = b'~Module signature appended~\n'


def elf_modinfo(path):
    """Return {'vermagic', 'depends' [list], 'name', 'signed', 'arch', 'fields'} from a .ko's .modinfo
    section (ELF64/ELF32, either endianness). Raises ValueError if not an ELF module."""
    import struct
    data = Path(path).read_bytes()
    if data[:4] != b'\x7fELF':
        raise ValueError(f'{path}: not ELF')
    is64, end = data[4] == 2, '<' if data[5] == 1 else '>'
    if is64:
        shoff, = struct.unpack_from(end + 'Q', data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from(end + 'HHH', data, 0x3A)
    else:
        shoff, = struct.unpack_from(end + 'I', data, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from(end + 'HHH', data, 0x2E)

    def sec(i):
        o = shoff + i * shentsize
        if is64:
            name, _, _, _, off, size = struct.unpack_from(end + 'IIQQQQ', data, o)
        else:
            name, _, _, _, off, size = struct.unpack_from(end + 'IIIIII', data, o)
        return name, off, size
    if not shnum or shstrndx >= shnum:
        raise ValueError(f'{path}: no section headers')
    _, stro, _ = sec(shstrndx)
    info = None
    for i in range(shnum):
        n, off, size = sec(i)
        nm = data[stro + n:data.index(b'\0', stro + n)]
        if nm == b'.modinfo':
            info = data[off:off + size]
    if info is None:
        raise ValueError(f'{path}: no .modinfo section (not a kernel module)')
    fields = {}
    for kv in info.split(b'\0'):
        if b'=' in kv:
            k, v = kv.decode(errors='replace').split('=', 1)
            fields.setdefault(k, []).append(v)
    dep = fields.get('depends', [''])[0]
    return {'vermagic': fields.get('vermagic', [None])[0], 'name': fields.get('name', [None])[0],
            'depends': [d for d in dep.split(',') if d], 'signed': data.endswith(MODULE_SIG_MAGIC),
            'arch': elf_arch(path), 'fields': {k: v for k, v in fields.items() if k in ('license', 'version', 'srcversion', 'intree')}}
