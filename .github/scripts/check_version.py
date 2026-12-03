"""Stop two builds from sharing a version number (#147).

python .github/scripts/check_version.py BASE_REF

- pyproject.toml and src/imagepipe/__init__.py must carry the same version;
- that version must be higher than the one in pyproject.toml at BASE_REF (the base branch for a pull request,
  the previous commit on main for a push).
"""

import re
import subprocess
import sys
from pathlib import Path


def version_of(text: str, pattern: str) -> str:
    m = re.search(pattern, text, re.M)
    if not m:
        sys.exit(f"no version found ({pattern})")
    return m.group(1)


def parse(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


PY = r'^version\s*=\s*"([^"]+)"'
here = version_of(Path("pyproject.toml").read_text(), PY)
init = version_of(Path("src/imagepipe/__init__.py").read_text(), r'^__version__\s*=\s*"([^"]+)"')
if here != init:
    sys.exit(f"pyproject.toml says {here} but src/imagepipe/__init__.py says {init} - bump both")
base_ref = sys.argv[1]
try:
    base_text = subprocess.run(["git", "show", f"{base_ref}:pyproject.toml"], check=True, capture_output=True,
                               text=True).stdout
except subprocess.CalledProcessError:
    print(f"no pyproject.toml at {base_ref} (first build in this repo): version {here} OK")
    sys.exit(0)
base = version_of(base_text, PY)
if parse(here) <= parse(base):
    sys.exit(f"version {here} is not higher than {base} on {base_ref} - take the latest main and bump from its "
             "version")
print(f"version {here} > {base} on {base_ref}: OK")
