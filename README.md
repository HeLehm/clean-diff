# Clean Diff Summary

A GitHub Action that posts a **categorized, "cleaned" diff summary** as a
**sticky comment** on every push to a pull request.

A raw `+1800 / -500` diff stat mixes the change that actually matters (your
source logic) with high-volume noise: generated type stubs, DB migrations,
tests, templates, docs, and comment/blank lines. This action buckets the diff
by configurable rules and, for the buckets you choose, splits lines into **real
code vs comments/docstrings vs blank** — so the real logic delta is obvious.

```
## 📊 Cleaned diff summary
`a1b2c3d…e4f5g6h` · 12 commit(s)

### By file category
| Category            | Files | Added  | Removed |    Net |
|---------------------|------:|-------:|--------:|-------:|
| 🗃️ DB migrations    |    12 |  +1858 |      -0 |  +1858 |
| 🧩 Type stubs        |    17 |  +5370 |     -11 |  +5359 |
| 🧪 Tests            |    93 | +18361 |   -3889 | +14472 |
| 🐍 Backend code     |   139 | +17799 |   -6013 | +11786 |
| 🗂️ Other            |     2 |   +357 |    -316 |    +41 |
| **Total**           |   495 | +48207 |  -14703 | +33504 |

### Source-file lines
| Kind                | Added  | Removed |
|---------------------|-------:|--------:|
| Real code           | +14055 |   -2837 |
| Comments/docstrings |  +4180 |    -941 |
| Blank               |  +2805 |    -319 |

> Real logic change: +14055 / -2837 — the rest is stubs, tests, docs & comments.
```

## Usage

Add a workflow to **the consumer repo** (the one whose PRs you want summarized):

```yaml
# .github/workflows/pr-diff-summary.yml
name: PR Diff Summary

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read        # to diff
  pull-requests: write  # to comment

concurrency:
  group: clean-diff-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  diff-summary:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0          # REQUIRED: full history to diff against base
      - uses: HeLehm/clean-diff@v1
        with:
          config: .diff-summary.toml   # optional; omit to use built-in defaults
```

That's it. The summary updates in place on every push (one comment, no clutter).
With no config file present, it falls back to sensible Python defaults.

### Inputs

| Input            | Default              | Description                                            |
|------------------|----------------------|--------------------------------------------------------|
| `config`         | `.diff-summary.toml` | Path to a TOML bucket config; built-in defaults if absent. |
| `header`         | `clean-diff`         | Sticky-comment id; change to run multiple summaries on one PR. |
| `python-version` | `3.12`               | Python used to run the engine (needs 3.11+ for TOML).  |

## Configuration

Create `.diff-summary.toml` at the consumer repo root. Buckets are evaluated
**top-to-bottom; the first match wins.** Anything matching no bucket lands in an
automatic **"Other / uncategorized"** bucket and is listed in the comment so you
can add a rule for it. The bucket totals always reconcile to the raw diff.

```toml
# Match HTML/Jinja that lives in any directory named "templates".
[[bucket]]
key = "templates"
label = "🖼️ Templates"
[[bucket.rule]]
ext = ["html", "htm", "jinja", "j2"]
dir = ["templates"]

# Stubs live under typings/ here, not stubs/.
[[bucket]]
key = "stubs"
label = "🧩 Type stubs"
globs = ["**/typings/**", "**/*.pyi"]

# Mark the buckets whose lines should be split into code/comment/blank.
[[bucket]]
key = "source"
label = "🟢 Source code"
globs = ["**/*.py"]
lines = true
```

### Matching primitives

Each bucket matches a file if it matches **any** `globs` entry **or any** rule.

**`globs`** — gitignore-style patterns:

| Pattern        | Matches                                              |
|----------------|------------------------------------------------------|
| `*.pyi`        | basename at any depth (no slash → match anywhere)    |
| `src/*.py`     | direct children of `src/` (a `*` never crosses `/`)  |
| `**/tests/**`  | a `tests/` directory at any depth                    |
| `.github/**`   | rooted: only at the repo root                        |

**`[[bucket.rule]]`** — structured rules. Within one rule **all** listed
conditions must hold (AND); list multiple `[[bucket.rule]]` blocks to OR them:

| Key          | Meaning                                                  |
|--------------|----------------------------------------------------------|
| `ext`        | file extension is in this list (no dot, case-insensitive)|
| `dir`        | some path segment equals one of these names              |
| `name`       | basename matches one of these globs                      |
| `path_regex` | a regex search anywhere in the full path                 |

Example — keep generated Django migrations out of the logic count:

```toml
[[bucket]]
key = "migrations"
label = "🗃️ DB migrations"
[[bucket.rule]]
path_regex = "/migrations/"
```

### Line analysis

Add `lines = true` to any bucket to break its files' changed lines into **real
code / comments+docstrings / blank**, and drive the **"Real logic change"**
headline. Comment detection covers `#` and `//`/`/* */` languages and Python
triple-quote docstrings (approximate across hunks). Tune via:

```toml
[lines]
docstring_exts = ["py", "pyi"]
[lines.comment_prefixes]
lua = ["--"]
```

See [`examples/django-monorepo.toml`](examples/django-monorepo.toml) for a full
config (Django apps + React frontend + migrations + stubs + templates).

## Notes

- **`fetch-depth: 0` is required** on the checkout step — the diff needs the
  base commit's history.
- **Cost:** stdlib-only, no `pip install`; the job runs in seconds, well within
  the GitHub Actions free tier (public repos unlimited; private repos
  2,000 min/month free).
- Categorization is heuristic (path rules + comment-line detection); docstring
  boundaries are approximate.

## License

MIT — see [LICENSE](LICENSE).
