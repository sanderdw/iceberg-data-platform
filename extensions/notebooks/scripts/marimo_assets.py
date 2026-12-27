"""Write notebooks_portal/marimo_assets.txt, the build files of the pinned marimo, in the format of `sha256sum`.

  uv run python -m scripts.marimo_assets    # after a marimo update
"""

from hashlib import sha256
from importlib.metadata import files

from notebooks_portal.app import MARIMO_ASSETS

PREFIX = "marimo/_static/"


def render():
    found = {
        path.as_posix().removeprefix(PREFIX): sha256(path.read_binary()).hexdigest()
        for path in files("marimo")
        if path.as_posix().startswith(PREFIX + "assets/")
    }
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(found.items()))


if __name__ == "__main__":
    MARIMO_ASSETS.write_text(render())
    print(f"Wrote {MARIMO_ASSETS}")
