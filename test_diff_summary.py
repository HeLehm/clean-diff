"""Unit tests for the glob/rule matching and line classification."""

from __future__ import annotations

import diff_summary as ds


def _bucket(key='x', label='X', globs=None, rules=None, lines=False):
    return ds.Bucket(
        key=key, label=label, globs=globs or [], rules=rules or [], lines=lines
    ).compile()


# --- glob_to_regex ---------------------------------------------------------- #


def test_slashless_glob_matches_basename_at_any_depth():
    pat = ds.glob_to_regex('*.pyi')
    assert pat.match('foo.pyi')
    assert pat.match('a/b/foo.pyi')
    assert not pat.match('foo.py')


def test_doublestar_slash_matches_zero_or_more_segments():
    pat = ds.glob_to_regex('**/templates/**')
    assert pat.match('templates/x.html')
    assert pat.match('app/payment/templates/x.html')
    assert pat.match('app/templates/sub/x.html')
    assert not pat.match('app/static/x.html')


def test_single_star_does_not_cross_slash():
    pat = ds.glob_to_regex('src/*.py')
    assert pat.match('src/a.py')
    assert not pat.match('src/sub/a.py')


def test_rooted_pattern_is_anchored():
    pat = ds.glob_to_regex('.github/**')
    assert pat.match('.github/workflows/ci.yml')
    assert not pat.match('pkg/.github/x.yml')


# --- structured rules: "html in a templates dir" --------------------------- #


def test_rule_ext_and_dir():
    b = _bucket(rules=[ds.Rule(ext=['html', 'jinja'], dir=['templates'])])
    assert b.matches('learnlytics-app/payment/templates/pay.html')
    assert b.matches('app/templates/base.jinja')
    # right ext, wrong dir
    assert not b.matches('app/static/widget.html')
    # right dir, wrong ext
    assert not b.matches('app/templates/logic.py')


def test_rule_name_and_path_regex():
    b = _bucket(rules=[ds.Rule(name=['conftest.py'])])
    assert b.matches('tests/conftest.py')
    assert not b.matches('tests/test_x.py')
    b2 = _bucket(rules=[ds.Rule(path_regex=r'/migrations/')])
    assert b2.matches('app/orders/migrations/0001_initial.py')
    assert not b2.matches('app/orders/models.py')


def test_glob_or_rule_is_union():
    b = _bucket(globs=['*.pyi'], rules=[ds.Rule(dir=['typings'])])
    assert b.matches('a/foo.pyi')  # via glob
    assert b.matches('app/typings/bar.txt')  # via rule
    assert not b.matches('app/src/main.py')


# --- bucket_for: first match wins, else 'other' ---------------------------- #


def test_bucket_for_precedence_and_other():
    buckets = [
        _bucket('tests', 'T', globs=['**/tests/**']),
        _bucket('source', 'S', globs=['**'], lines=True),
    ]
    assert ds.bucket_for('app/tests/test_a.py', buckets) == 'tests'
    assert ds.bucket_for('app/main.py', buckets) == 'source'
    no_catchall = [_bucket('tests', 'T', globs=['**/tests/**'])]
    assert ds.bucket_for('app/main.py', no_catchall) == ds.OTHER_KEY


# --- line classification ---------------------------------------------------- #


def test_classify_python_comment_blank_code():
    cfg = ds.Config.default()
    assert ds.classify_line('', 'py', cfg, False)[0] == 'blank'
    assert ds.classify_line('# a note', 'py', cfg, False)[0] == 'comment'
    assert ds.classify_line('x = 1', 'py', cfg, False)[0] == 'code'


def test_classify_docstring_toggles_state():
    cfg = ds.Config.default()
    kind, in_doc = ds.classify_line('"""opening', 'py', cfg, False)
    assert kind == 'comment' and in_doc is True
    kind, in_doc = ds.classify_line('still inside', 'py', cfg, in_doc)
    assert kind == 'comment' and in_doc is True
    kind, in_doc = ds.classify_line('closing"""', 'py', cfg, in_doc)
    assert kind == 'comment' and in_doc is False
    # one-line docstring does not leave state open
    kind, in_doc = ds.classify_line('"""one liner"""', 'py', cfg, False)
    assert kind == 'comment' and in_doc is False


def test_classify_slash_language():
    cfg = ds.Config.default()
    assert ds.classify_line('// note', 'ts', cfg, False)[0] == 'comment'
    assert ds.classify_line('const x = 1', 'ts', cfg, False)[0] == 'code'


if __name__ == '__main__':
    import traceback

    fns = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f'PASS {fn.__name__}')
        except Exception:  # noqa: BLE001
            failed += 1
            print(f'FAIL {fn.__name__}')
            traceback.print_exc()
    print(f'\n{len(fns) - failed}/{len(fns)} passed')
    raise SystemExit(1 if failed else 0)
