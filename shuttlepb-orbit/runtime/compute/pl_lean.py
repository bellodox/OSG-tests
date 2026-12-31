# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Static Lean 4 source scanner: import closure, gap tokens, declarations, and a
text-level statement comparison. It parses source text only. It never runs Lean, so it
proves nothing about whether a proof compiles; kernel acceptance and the axiom report
come from the Lean/Comparator plugin and are ingested as receipts.
"""
from __future__ import annotations
import hashlib
import json
import re
import subprocess
from pathlib import Path
from engine import req, sha, Fault

_START = re.compile(
    r"(?P<lc>--)|(?P<bc>/-)|(?P<raw>(?<![\w'])r(?P<h>#*)\")|(?P<str>\")"
    r"|(?P<chr>(?<![\w'!?.])'(?:\\[^'\n]{1,8}|[^'\\\n])')", re.S)
_STR_END = re.compile(r'"(?:[^"\\]|\\.)*?"', re.S)
_BLOCK = re.compile(r'/-|-/')
_BLANK = re.compile(r'[^\n]')


def _blank(seg):
    return _BLANK.sub(' ', seg)


def strip_lean(src):
    """Blank comments and string/char literals, preserving length and line breaks.
    Block comments nest, as in Lean 4."""
    out, pos, n = [], 0, len(src)
    while True:
        m = _START.search(src, pos)
        if m is None:
            out.append(src[pos:])
            break
        out.append(src[pos:m.start()])
        i = m.start()
        if m.group('lc'):
            j = src.find('\n', i)
            j = n if j < 0 else j
        elif m.group('bc'):
            depth, j = 1, i + 2
            while depth:
                k = _BLOCK.search(src, j)
                if k is None:
                    j = n
                    break
                depth += 1 if k.group() == '/-' else -1
                j = k.end()
        elif m.group('raw'):
            end = '"' + m.group('h')
            k = src.find(end, m.end())
            j = n if k < 0 else k + len(end)
        elif m.group('str'):
            k = _STR_END.match(src, i)
            j = n if k is None else k.end()
        else:
            j = m.end()
        out.append(_blank(src[i:j]))
        pos = j
    return ''.join(out)


_IMPORT = re.compile(r"^[ \t]*(?:(?:public|meta)[ \t]+)*import(?:[ \t]+all)?[ \t]+(\S+)[ \t]*$")
_HEADER_OK = re.compile(r"^[ \t]*(?:module|prelude)?[ \t]*$")


def parse_header(stripped):
    """Imports of a Lean 4 file header (`module`, `prelude`, `[public|meta] import [all] M`)."""
    imports = []
    for line in stripped.split('\n'):
        m = _IMPORT.match(line)
        if m:
            imports.append(m.group(1))
        elif not _HEADER_OK.match(line):
            break
    return imports


GAP = {
    'sorry': re.compile(r"(?<![\w.'])sorry(?![\w'])"),
    'admit': re.compile(r"(?<![\w.'])admit(?![\w'])"),
    'native_decide': re.compile(r"(?<![\w.'])native_decide(?![\w'])"),
    'axiom': re.compile(r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)*(?:(?:private|protected|public|noncomputable|unsafe)[ \t]+)*axiom[ \t]+", re.M),
    'opaque': re.compile(r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)*(?:(?:private|protected|public|noncomputable|unsafe)[ \t]+)*opaque[ \t]+", re.M),
    'implemented_by': re.compile(r"(?<![\w.'])implemented_by(?![\w'])"),
    'unsafe': re.compile(r"(?<![\w.'])unsafe[ \t]+(?:def|opaque|structure|inductive|instance)"),
    'extern': re.compile(r"@\[[^\]\n]*\bextern\b"),
}


def gap_counts(stripped):
    return {k: len(p.findall(stripped)) for k, p in GAP.items() if p.search(stripped)}


def module_path(root, mod):
    parts = [p.strip('«»') for p in mod.split('.')]
    return Path(root).joinpath(*parts[:-1], parts[-1] + '.lean')


def _inside(root, real_root, mod):
    """Path of the module file if it is a regular file whose real path stays under the real root
    (symlinks and '..' in module names cannot escape), else None."""
    p = module_path(root, mod)
    if not p.is_file():
        return None
    try:
        p.resolve().relative_to(real_root)
    except ValueError:
        return None
    return p


def scan_closure(root, module, limit=20000, charge=None):
    """Breadth-first import closure inside `root`. Imports that do not resolve to a file under
    root are external (Mathlib, Lean core, other packages) and are listed, not scanned."""
    root = Path(root)
    real_root = root.resolve()
    top = module.split('.')[0]
    mods, externals, missing = {}, set(), set()
    queue = [module]
    while queue:
        m = queue.pop()
        if m in mods:
            continue
        req(len(mods) < limit, 'Closure too large', 'SIZE_LIMIT')
        p = _inside(root, real_root, m)
        if p is None:
            req(m != module, 'Root module file not found', 'NOT_FOUND')
            (missing if m.split('.')[0] == top else externals).add(m)
            continue
        raw = p.read_bytes()
        text = raw.decode('utf-8')
        if charge is not None:
            charge('lean_scan_lines', text.count('\n') + 1)
        st = strip_lean(text)
        imps = parse_header(st)
        internal, ext = [], []
        for i in imps:
            (internal if _inside(root, real_root, i) is not None else ext).append(i)
        for i in ext:
            (missing if i.split('.')[0] == top else externals).add(i)
        mods[m] = {'lines': text.count('\n'), 'sha256': hashlib.sha256(raw).hexdigest(),
                   'imports': sorted(set(internal)), 'externals': sorted(set(ext)), 'gaps': gap_counts(st)}
        queue.extend(internal)
    return {'root_module': module, 'modules': mods,
            'externals': sorted({e.split('.')[0] for e in externals}), 'missing_internal': sorted(missing)}


def closure_digest(c):
    return sha(sorted([m, v['sha256']] for m, v in c['modules'].items()))


def summarize(c):
    gaps, gap_modules = {}, {}
    for m, v in c['modules'].items():
        for k, n in v['gaps'].items():
            gaps[k] = gaps.get(k, 0) + n
            gap_modules.setdefault(k, []).append(m)
    return {'modules': len(c['modules']), 'lines': sum(v['lines'] for v in c['modules'].values()),
            'closure_digest': closure_digest(c), 'externals': c['externals'], 'gaps': gaps,
            'gap_modules': {k: sorted(v)[:64] for k, v in gap_modules.items()},
            'missing_internal': c['missing_internal']}


def diff_closures(a, b):
    sa, sb = set(a['modules']), set(b['modules'])
    return {'only_a': sorted(sa - sb), 'only_b': sorted(sb - sa), 'shared': len(sa & sb)}


# ---------------- declarations ----------------
_DECL = re.compile(
    r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)*(?P<mods>(?:(?:private|protected|public|noncomputable|partial|unsafe|nonrec|meta)[ \t]+)*)"
    r"(?P<kind>theorem|lemma|def|abbrev|instance|structure|class|inductive|opaque|axiom|example)[ \t]+(?P<name>[^\s:(\[{⦃]+)?")
_NS = re.compile(r"^[ \t]*(?:(?:public|meta|noncomputable|private|protected)[ \t]+)*namespace[ \t]+(\S+)")
_SEC = re.compile(r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)*(?:(?:public|meta|noncomputable|private|protected)[ \t]+)*section(?:[ \t]+(\S+))?[ \t]*$")
_MUT = re.compile(r"^[ \t]*mutual[ \t]*$")
_END = re.compile(r"^[ \t]*end(?:[ \t]+(\S+))?[ \t]*$")


def declarations(stripped):
    """Declarations with namespace-qualified names. Heuristic and line based: names produced by
    `export`, `alias`, macros or generated declarations are not seen, and `instance` without a
    name is skipped. Use the plugin export for authoritative names."""
    stack, out = [], []
    for ln, line in enumerate(stripped.split('\n'), 1):
        m = _NS.match(line)
        if m:
            stack.append(m.group(1))
            continue
        if _SEC.match(line) or _MUT.match(line):
            stack.append('')
            continue
        if _END.match(line):
            if stack:
                stack.pop()
            continue
        d = _DECL.match(line)
        if d and d.group('name'):
            name = d.group('name')
            if name.startswith('_root_.'):
                full = name[len('_root_.'):]
            else:
                full = '.'.join([s for s in stack if s] + [name])
            out.append({'name': full, 'kind': d.group('kind'), 'line': ln, 'private': 'private' in d.group('mods')})
    return out


def find_declaration(root, module, full_name):
    p = module_path(root, module)
    req(p.is_file(), 'Module file not found', 'NOT_FOUND')
    st = strip_lean(p.read_text(encoding='utf-8'))
    hits = [d for d in declarations(st) if d['name'] == full_name]
    return hits[0] if hits else None


# ---------------- statement comparison ----------------
def _norm(s):
    return re.sub(r'\s+', ' ', s).strip()


def _blocks(stripped):
    """Column-0 command blocks: a block runs to the next line starting at column 0."""
    lines = stripped.split('\n')
    blocks, cur = [], []
    for line in lines:
        if line[:1] not in (' ', '\t', '') and cur:
            blocks.append('\n'.join(cur))
            cur = []
        if line.strip() or cur:
            cur.append(line)
    if cur:
        blocks.append('\n'.join(cur))
    return [b for b in (x.strip() for x in blocks) if b]


def theorem_statement(stripped, name):
    """Text of the type of `theorem name`, up to the top-level `:=`; short name, as written."""
    short = name.split('.')[-1]
    m = re.search(r"(?<![\w.'])(?:theorem|lemma)[ \t]+" + re.escape(short) + r"(?![\w.'])", stripped)
    if m is None:
        return None
    depth, i, n = 0, m.end(), len(stripped)
    pairs = {'(': 1, '[': 1, '{': 1, '⟨': 1, '⦃': 1, ')': -1, ']': -1, '}': -1, '⟩': -1, '⦄': -1}
    while i < n:
        c = stripped[i]
        depth += pairs.get(c, 0)
        if depth == 0 and stripped.startswith(':=', i):
            return _norm(stripped[m.start():i])
        i += 1
    return None


def compare_statement(challenge_text, solution_text, theorem):
    """Static pre-screen only: the Comparator plugin decides equality of the elaborated types."""
    cs, ss = strip_lean(challenge_text), strip_lean(solution_text)
    ct, st = theorem_statement(cs, theorem), theorem_statement(ss, theorem)
    req(ct is not None, 'Theorem not found in the challenge file', 'NOT_FOUND')
    req(st is not None, 'Theorem not found in the solution file', 'NOT_FOUND')
    short = theorem.split('.')[-1]
    skip = re.compile(r"^(?:(?:private|protected|public|noncomputable)\s+)*(?:theorem|lemma)\s+" + re.escape(short) + r"(?![\w.'])")
    cblocks = [_norm(b) for b in _blocks(cs) if not skip.match(b) and not _IMPORT.match(b.split('\n')[0])]
    sblocks = {_norm(b) for b in _blocks(ss)}
    cset = set(cblocks)
    missing = [b[:96] for b in cblocks if b not in sblocks]
    extra = [b[:96] for b in _blocks(ss) if _norm(b) not in cset and not skip.match(b)
             and not _IMPORT.match(b.split('\n')[0]) and not b.startswith(('theorem', 'private theorem', 'lemma'))]
    declared = {d['name'].split('.')[-1] for d in declarations(cs)} | {d['name'].split('.')[-1] for d in declarations(ss)}
    idents = sorted({t.rstrip('.') for t in re.findall(r"[^\W\d][\w.'!?]*", ct)} & (declared - {short}))
    return {'statement_identical': ct == st, 'challenge_statement_sha256': hashlib.sha256(ct.encode()).hexdigest(),
            'solution_statement_sha256': hashlib.sha256(st.encode()).hexdigest(),
            'blocks_checked': len(cblocks), 'challenge_blocks_missing_in_solution': missing,
            'solution_only_blocks': extra[:32], 'local_names_in_statement': idents,
            'note': 'Static text comparison. Not a type-level check; run Comparator for that.'}


# ---------------- project metadata ----------------
def read_comparator_config(project_root, config_rel):
    root = Path(project_root)
    cfg = json.loads((root / config_rel).read_text())
    req(isinstance(cfg, dict) and {'challenge_module', 'solution_module', 'theorem_names', 'permitted_axioms'} <= set(cfg),
        'Not a Comparator config')
    cp = _inside(root, root.resolve(), cfg['challenge_module'])
    req(cp is not None, 'Challenge file not found under root', 'NOT_FOUND')
    return {'challenge_module': cfg['challenge_module'], 'solution_module': cfg['solution_module'],
            'theorems': list(cfg['theorem_names']), 'permitted_axioms': sorted(cfg['permitted_axioms']),
            'challenge_sha256': hashlib.sha256(cp.read_bytes()).hexdigest(), 'challenge_path': str(cp)}


def project_info(root):
    root = Path(root)
    info = {'name': root.resolve().parent.name if root.name == 'lean' else root.resolve().name}
    for d in (root, root.parent):
        if (d / '.git').exists():
            r = subprocess.run(['git', '-C', str(d), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                info['commit'] = r.stdout.strip()
            break
    tc = root / 'lean-toolchain'
    if tc.is_file():
        info['toolchain'] = tc.read_text().strip()
    mf = root / 'lake-manifest.json'
    if mf.is_file():
        for p in json.loads(mf.read_text()).get('packages', []):
            if p.get('name', '').lower() == 'mathlib':
                info['mathlib_rev'] = p.get('rev')
    return info
