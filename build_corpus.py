"""Builds the chunk corpus offline. Example:

    .venv\\Scripts\\python.exe build_corpus.py "C:/Projects/india-code-en/laws" --workers 8 --vocab "C:/Projects/india-code-en/legal_vocab.txt"
    .venv\\Scripts\\python.exe build_corpus.py judgments/ --type judgment --out data/build_judgments

See backend/app/corpus_build/build.py for all options.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.corpus_build.build import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
