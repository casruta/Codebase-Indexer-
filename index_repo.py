"""AI Indexing Tool — thin wrapper for backward compatibility.

Usage:
    python index_repo.py [path]

For full options, install the package and use:
    codebase-index --help
"""

import sys
import os

# Allow running without pip install by adding src/ to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from codebase_indexer.cli import main

if __name__ == "__main__":
    main()
