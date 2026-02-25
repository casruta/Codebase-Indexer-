# AI Codebase Indexer

Generates a `CODEBASE_INDEX.md` file that gives AI assistants (Claude, ChatGPT, Cursor, etc.) a complete map of your repo — without reading every file.

## What it does

Scans your project and creates a single markdown file containing:
- **Directory tree** of the entire repo
- **Sub-project detection** (auto-finds separate projects inside a monorepo)
- **File summaries** — Python functions/classes, CSV columns/rows, notebook headings, dependencies
- **Vendor collapsing** — large library folders (node_modules, poppler, etc.) get summarized in one line instead of hundreds

## Install

```bash
cd "AI Indexing Tool"
pip install -e .
```

## Usage

```bash
codebase-index                              # index current directory
codebase-index C:\path\to\repo              # index a specific repo
codebase-index --max-lines 2000             # limit output size
codebase-index --focus "src,tests"          # only index specific folders
codebase-index --exclude "*.xlsx,plots/*"   # skip certain files
codebase-index --no-gitignore               # include git-ignored files
```

## How to use with Claude Code

Add this line to your project's `CLAUDE.md`:

```
Read CODEBASE_INDEX.md before exploring the codebase.
```

Then re-run `codebase-index` whenever your project changes significantly.
