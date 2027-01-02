"""Compile the Worker's modules into src/compiled_modules.py, so that the site doesn't have to.

Runs before every deploy (see migrate.sh). It needs Python 3.12, like the Worker. The result
of another version is ignored by main.py, which then compiles the source itself.
"""

import base64
import marshal
import zlib
from importlib.util import MAGIC_NUMBER, source_hash
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
TARGET = SRC / "compiled_modules.py"


def build(src=SRC):
    sources = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(src.glob("*.py")) if path.stem not in ("main", TARGET.stem)
    }
    code = {name: compile(text, f"{name}.py", "exec", dont_inherit=True) for name, text in sources.items()}
    hashes = {name: source_hash(text.encode("utf-8")) for name, text in sources.items()}
    data = base64.b64encode(zlib.compress(marshal.dumps(code), 9))
    return (
        '"""Made by scripts/compile_worker.py. Do not edit or commit."""\n'
        f"MAGIC = {MAGIC_NUMBER!r}\nHASHES = {hashes!r}\nDATA = {data!r}\n"
    )


if __name__ == "__main__":
    text = build()
    # "wrangler dev" builds again after every change in src, so don't touch an unchanged file
    if not TARGET.exists() or TARGET.read_text(encoding="utf-8") != text:
        TARGET.write_text(text, encoding="utf-8")
    print(f"{TARGET.name}: {len(text) // 1000} KB")
