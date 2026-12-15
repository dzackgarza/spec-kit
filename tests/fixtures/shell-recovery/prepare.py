from __future__ import annotations

from pathlib import Path


with Path("prepare-count").open("a") as stream:
    stream.write("called\n")
