from __future__ import annotations

import sys
import time
from pathlib import Path


target = Path(sys.argv[1])
for _ in range(400):
    with target.open("a") as stream:
        stream.write(".")
    time.sleep(0.05)
