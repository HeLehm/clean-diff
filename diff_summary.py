#!/usr/bin/env python3
"""Generate a categorized "cleaned" diff summary for a pull request.

Splits a git diff range into configurable file-category buckets and, within
buckets marked for line analysis, classifies each changed line as real code,
comment/docstring, or blank — surfacing the change that actually matters under
the noise of generated stubs, tests, templates, docs and comments.

Buckets are defined in a TOML config (``.diff-summary.toml`` by default). When
no config is found, sensible Python-oriented defaults are used. Anything that
matches no bucket falls into an "Other / uncategorized" bucket whose files are
listed so you can add a rule for them. Stdlib only — no third-party deps.

Usage:
    python diff_summary.py <base> <head> [--config FILE] [--output FILE]
    python diff_summary.py            # base/head from env, built-in defaults
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# Bucket model
# --------------------------------------------------------------------------- #


@dataclass
class Rule:
    """A structured match rule. All present conditions must hold (AND)."""

    ext: list[str] = field(default_factory=list)  # extension (no dot)
    dir: list[str] = field(default_factory=list)  # any path segment equals
    name: list[str] = field(default_factory=list)  # basename glob
    path_regex: str | None = None  # regex search over full path

    def matches(self, path: str, segs: list[str], base: str, ext: str) -> bool:
        if not (self.ext or self.dir or self.name or self.path_regex):
            return False
        if self.ext and ext not in {e.lower().lstrip('.') for e in self.ext}:
            return False
        if self.dir and not (set(self.dir) & set(segs[:-1])):
            return False
        if self.name and not any(_fnmatch_base(base, g) for g in self.name):
            return False
        if self.path_regex and not re.search(self.path_regex, path):
            return False
        return True


@dataclass
class Bucket:
    """A named category: matches files via globs OR structured rules."""

    key: str
    label: str
    globs: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    lines: bool = False  # analyse code/comment/blank for this bucket's files
    _patterns: list[re.Pattern[str]] = field(default_factory=list, repr=False)

    def compile(self) -> Bucket:
        self._patterns = [glob_to_regex(g) for g in self.globs]
        return self

    def matches(self, path: str) -> bool:
        segs = path.split('/')
        base = segs[-1]
        ext = base.rsplit('.', 1)[1].lower() if '.' in base else ''
        if any(p.match(path) for p in self._patterns):
            return True
        return any(r.matches(path, segs, base, ext) for r in self.rules)


# --------------------------------------------------------------------------- #
# Glob matching (gitignore-ish: ** spans dirs, slash-less = match basename)
# --------------------------------------------------------------------------- #


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a glob (supporting **, *, ?) into an anchored regex.

    Semantics follow .gitignore intuition:
      * a pattern with no '/' matches the basename at any depth
      * '**/' matches zero or more leading path segments
      * '**' matches anything (including '/'), '*' anything but '/',
        '?' a single non-'/' character.
    """
    pat = pattern if '/' in pattern else f'**/{pattern}'
    out: list[str] = ['^']
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == '*':
            if pat[i + 1 : i + 2] == '*':
                if pat[i + 2 : i + 3] == '/':
                    out.append('(?:.*/)?')  # **/ -> zero+ segments
                    i += 3
                    continue
                out.append('.*')  # ** -> anything
                i += 2
                continue
            out.append('[^/]*')  # * -> anything but '/'
            i += 1
            continue
        if c == '?':
            out.append('[^/]')
        else:
            out.append(re.escape(c))
        i += 1
    out.append(r'/?$')  # tolerate an optional trailing slash
    return re.compile(''.join(out))


def _fnmatch_base(base: str, pat: str) -> bool:
    return glob_to_regex(pat).match(base) is not None


# --------------------------------------------------------------------------- #
# Built-in defaults (used when no config defines buckets)
# --------------------------------------------------------------------------- #


def default_buckets() -> list[Bucket]:
    return [
        Bucket('tests', '🧪 Tests', globs=[
            'tests/**', '**/tests/**', 'test_*.py', '*_test.py',
            'conftest.py', '*.test.*', '*.spec.*',
        ]),
        Bucket('stubs', '🧩 Type stubs', globs=[
            '*.pyi', 'stubs/**', '**/typings/**',
        ]),
        Bucket('docs', '📄 Docs', globs=[
            '*.md', '*.rst', '*.txt', 'docs/**',
            'README*', 'NOTES*', 'CHANGELOG*', 'LICENSE*',
        ]),
        Bucket('config', '⚙️ Config/CI', globs=[
            '*.toml', '*.cfg', '*.ini', '*.json', '*.yaml', '*.yml',
            '.gitignore', '.gitmodules', '.gitattributes', '.editorconfig',
            '.pre-commit-config.yaml', '*.lock', '.github/**',
        ]),
        Bucket('data', '📦 Data/generated', globs=[
            'data/**', 'output/**', 'models/**', 'cache/**',
            '*.csv', '*.tsv', '*.parquet', '*.pdf', '*.ipynb',
            '*.png', '*.jpg', '*.jpeg', '*.svg',
        ]),
        Bucket('source', '🟢 Source code', globs=['**'], lines=True),
    ]


# Line-comment prefixes by file extension (the comment heuristic).
_HASH = ('#',)
_SLASH = ('//', '/*', '*', '*/')
DEFAULT_COMMENT_PREFIXES: dict[str, tuple[str, ...]] = {
    'py': _HASH, 'pyi': _HASH, 'sh': _HASH, 'bash': _HASH, 'rb': _HASH,
    'yaml': _HASH, 'yml': _HASH, 'toml': _HASH, 'cfg': _HASH, 'ini': _HASH,
    'js': _SLASH, 'jsx': _SLASH, 'ts': _SLASH, 'tsx': _SLASH, 'mjs': _SLASH,
    'c': _SLASH, 'h': _SLASH, 'cpp': _SLASH, 'hpp': _SLASH, 'java': _SLASH,
    'go': _SLASH, 'rs': _SLASH, 'swift': _SLASH, 'kt': _SLASH, 'scala': _SLASH,
    'scss': _SLASH, 'css': _SLASH,
}
DEFAULT_DOCSTRING_EXTS = {'py', 'pyi'}


@dataclass
class Config:
    """Resolved configuration: buckets + line-analysis settings."""

    buckets: list[Bucket]
    comment_prefixes: dict[str, tuple[str, ...]]
    docstring_exts: set[str]

    @staticmethod
    def default() -> Config:
        return Config(
            buckets=[b.compile() for b in default_buckets()],
            comment_prefixes=dict(DEFAULT_COMMENT_PREFIXES),
            docstring_exts=set(DEFAULT_DOCSTRING_EXTS),
        )


def load_config(path: str | None) -> Config:
    """Load a TOML config; fall back to built-in defaults if absent."""
    if not path or not os.path.isfile(path):
        return Config.default()

    import tomllib  # lazy: only needed when a config file exists

    with open(path, 'rb') as fh:
        raw = tomllib.load(fh)

    bucket_defs = raw.get('bucket', [])
    if not bucket_defs:
        buckets = [b.compile() for b in default_buckets()]
    else:
        buckets = []
        for b in bucket_defs:
            rules = [
                Rule(
                    ext=r.get('ext', []),
                    dir=r.get('dir', []),
                    name=r.get('name', []),
                    path_regex=r.get('path_regex'),
                )
                for r in b.get('rule', [])
            ]
            buckets.append(
                Bucket(
                    key=b['key'],
                    label=b['label'],
                    globs=b.get('globs', b.get('patterns', [])),
                    rules=rules,
                    lines=b.get('lines', False),
                ).compile()
            )

    lines_cfg = raw.get('lines', {})
    prefixes = dict(DEFAULT_COMMENT_PREFIXES)
    for ext, prefs in lines_cfg.get('comment_prefixes', {}).items():
        prefixes[ext.lower()] = tuple(prefs)
    docstring_exts = set(
        lines_cfg.get('docstring_exts', DEFAULT_DOCSTRING_EXTS)
    )
    return Config(buckets, prefixes, docstring_exts)


# --------------------------------------------------------------------------- #
# Git plumbing
# --------------------------------------------------------------------------- #


def git(*args: str) -> str:
    """Run a git command and return stdout (text)."""
    return subprocess.run(
        ['git', *args], check=True, capture_output=True, text=True
    ).stdout


def parse_numstat(diff_range: str) -> list[tuple[int, int, str]]:
    """Return [(added, removed, path)] per file. Binary -> (0, 0, path)."""
    rows: list[tuple[int, int, str]] = []
    for line in git('diff', '--numstat', diff_range).splitlines():
        if not line.strip():
            continue
        a, r, path = line.split('\t', 2)
        if ' => ' in path:  # rename: use the new path
            path = path.split(' => ', 1)[1].replace('{', '').replace('}', '')
            path = path.replace('//', '/')
        added = 0 if a == '-' else int(a)
        removed = 0 if r == '-' else int(r)
        rows.append((added, removed, path))
    return rows


# --------------------------------------------------------------------------- #
# Line classification (the comment heuristic)
# --------------------------------------------------------------------------- #


@dataclass
class LineStat:
    code_add: int = 0
    code_del: int = 0
    comment_add: int = 0
    comment_del: int = 0
    blank_add: int = 0
    blank_del: int = 0


def ext_of(path: str) -> str:
    base = os.path.basename(path)
    return base.rsplit('.', 1)[1].lower() if '.' in base else ''


def classify_line(text: str, ext: str, cfg: Config, in_doc: bool) -> tuple[str, bool]:
    """Classify a changed line -> ('blank'|'comment'|'code', new_doc_state)."""
    s = text.strip()
    if s == '':
        return 'blank', in_doc

    if ext in cfg.docstring_exts:
        triple = s.count('"""') + s.count("'''")
        if in_doc:
            return 'comment', (triple % 2 == 0)
        if s.startswith('#'):
            return 'comment', False
        if triple >= 1:
            return 'comment', (triple % 2 == 1)
        return 'code', False

    for prefix in cfg.comment_prefixes.get(ext, ()):
        if s.startswith(prefix):
            return 'comment', in_doc
    return 'code', in_doc


def parse_source_lines(
    diff_range: str, line_paths: set[str], cfg: Config
) -> LineStat:
    """Walk a unified=0 diff, classifying +/- lines in line-analysed files."""
    out = git('diff', '--unified=0', '--no-color', diff_range)
    stat = LineStat()
    cur_path: str | None = None
    cur_ext = ''
    analyse = False
    add_doc = del_doc = False

    for line in out.splitlines():
        if line.startswith('diff --git '):
            cur_path, analyse = None, False
            add_doc = del_doc = False
            continue
        if line.startswith('+++ '):
            raw = line[4:].strip()
            cur_path = None if raw == '/dev/null' else raw[2:]
            if cur_path is not None:
                cur_ext = ext_of(cur_path)
                analyse = cur_path in line_paths
            continue
        if line.startswith(('---', '@@', '+++')):
            continue
        if not analyse or cur_path is None:
            continue
        if line.startswith('+'):
            kind, add_doc = classify_line(line[1:], cur_ext, cfg, add_doc)
            _bump(stat, kind, added=True)
        elif line.startswith('-'):
            kind, del_doc = classify_line(line[1:], cur_ext, cfg, del_doc)
            _bump(stat, kind, added=False)
    return stat


def _bump(stat: LineStat, kind: str, *, added: bool) -> None:
    attr = {'code': 'code', 'comment': 'comment', 'blank': 'blank'}[kind]
    suffix = 'add' if added else 'del'
    setattr(stat, f'{attr}_{suffix}', getattr(stat, f'{attr}_{suffix}') + 1)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #

OTHER_KEY, OTHER_LABEL = 'other', '🗂️ Other / uncategorized'
MAX_LISTED = 40


@dataclass
class FileStat:
    added: int = 0
    removed: int = 0
    files: int = 0


def bucket_for(path: str, buckets: list[Bucket]) -> str:
    for b in buckets:
        if b.matches(path):
            return b.key
    return OTHER_KEY


def _signed(added: int, removed: int) -> tuple[str, str, str]:
    return f'+{added}', f'-{removed}', f'{added - removed:+d}'


def _short(ref: str) -> str:
    return ref[:7] if len(ref) >= 7 else ref


def build_report(
    diff_range: str, base: str, head: str, cfg: Config
) -> str:
    rows = parse_numstat(diff_range)
    labels = {b.key: b.label for b in cfg.buckets}
    labels[OTHER_KEY] = OTHER_LABEL
    stats: dict[str, FileStat] = {k: FileStat() for k in labels}

    line_keys = {b.key for b in cfg.buckets if b.lines}
    line_paths: set[str] = set()
    other_files: list[tuple[int, int, str]] = []

    for added, removed, path in rows:
        key = bucket_for(path, cfg.buckets)
        fs = stats[key]
        fs.added += added
        fs.removed += removed
        fs.files += 1
        if key in line_keys:
            line_paths.add(path)
        if key == OTHER_KEY:
            other_files.append((added, removed, path))

    lines = (
        parse_source_lines(diff_range, line_paths, cfg)
        if line_paths
        else LineStat()
    )
    try:
        commits = git('rev-list', '--count', f'{base}..{head}').strip()
    except subprocess.CalledProcessError:
        commits = '?'

    out: list[str] = ['## 📊 Cleaned diff summary', '']
    out.append(f'`{_short(base)}…{_short(head)}` · {commits} commit(s)')
    out.append('')
    if not rows:
        out.append('_No file changes detected in this range._')
        return '\n'.join(out) + '\n'

    # Table 1 — by file category
    out.append('### By file category')
    out.append('')
    out.append('| Category | Files | Added | Removed | Net |')
    out.append('|---|---:|---:|---:|---:|')
    order = [b.key for b in cfg.buckets] + [OTHER_KEY]
    tot = FileStat()
    raw_add = sum(a for a, _, _ in rows)
    raw_del = sum(r for _, r, _ in rows)
    for key in order:
        fs = stats[key]
        if fs.files == 0:
            continue
        a, r, n = _signed(fs.added, fs.removed)
        out.append(f'| {labels[key]} | {fs.files} | {a} | {r} | {n} |')
        tot.added += fs.added
        tot.removed += fs.removed
        tot.files += fs.files
    ta, tr, tn = _signed(tot.added, tot.removed)
    out.append(f'| **Total** | **{tot.files}** | **{ta}** | **{tr}** | **{tn}** |')
    out.append('')

    # Defensive reconciliation: buckets must sum to the raw diff total.
    if (tot.added, tot.removed) != (raw_add, raw_del):
        out.append(
            f'> ⚠️ Reconciliation gap: buckets sum to +{tot.added}/-{tot.removed} '
            f'but the raw diff is +{raw_add}/-{raw_del}.'
        )
        out.append('')

    # Table 2 — analysed source lines
    if line_paths:
        out.append('### Source-file lines')
        out.append('')
        out.append('| Kind | Added | Removed |')
        out.append('|---|---:|---:|')
        out.append(f'| Real code | +{lines.code_add} | -{lines.code_del} |')
        out.append(
            f'| Comments/docstrings | +{lines.comment_add} '
            f'| -{lines.comment_del} |'
        )
        out.append(f'| Blank | +{lines.blank_add} | -{lines.blank_del} |')
        out.append('')
        out.append(
            f'> **Real logic change: +{lines.code_add} / -{lines.code_del}** '
            '— the rest is stubs, tests, docs, comments & blanks.'
        )
        out.append('')

    # Uncategorized files — list so a rule can be added.
    if other_files:
        out.append(
            f'<details><summary>🗂️ {len(other_files)} uncategorized file(s) '
            '— add a bucket rule?</summary>')
        out.append('')
        for added, removed, path in sorted(
            other_files, key=lambda x: -(x[0] + x[1])
        )[:MAX_LISTED]:
            out.append(f'- `{path}` (+{added}/-{removed})')
        if len(other_files) > MAX_LISTED:
            out.append(f'- …and {len(other_files) - MAX_LISTED} more')
        out.append('')
        out.append('</details>')
        out.append('')

    out.append(
        '<sub>Heuristic categorization by path rules + comment-line detection. '
        'Docstring boundaries are approximate.</sub>'
    )
    return '\n'.join(out) + '\n'


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def resolve_range(base: str | None, head: str | None) -> tuple[str, str, str]:
    base = base or os.environ.get('BASE_SHA') or 'origin/main'
    head = head or os.environ.get('HEAD_SHA') or 'HEAD'
    return f'{base}...{head}', base, head


def resolve_config_path(arg: str | None) -> str | None:
    return arg or os.environ.get('DIFF_SUMMARY_CONFIG') or '.diff-summary.toml'


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description='Cleaned PR diff summary')
    p.add_argument('base', nargs='?', help='base ref/sha')
    p.add_argument('head', nargs='?', help='head ref/sha')
    p.add_argument('--config', '-c', help='path to TOML bucket config')
    p.add_argument('--output', '-o', default='diff_summary.md')
    args = p.parse_args(argv)

    diff_range, base, head = resolve_range(args.base, args.head)
    cfg = load_config(resolve_config_path(args.config))
    report = build_report(diff_range, base, head, cfg)

    with open(args.output, 'w', encoding='utf-8') as fh:
        fh.write(report)
    sys.stdout.write(report)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
