from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


root = Path.cwd()
with (root / "attempt-count").open("a") as stream:
    stream.write("attempt\n")
attempts = len((root / "attempt-count").read_text().splitlines())
if attempts == 2 and int(os.environ["SECOND_EXIT_CODE"]):
    outcome = {"attempts": attempts, "exit_code": int(os.environ["SECOND_EXIT_CODE"])}
    (root / "operation-outcome.json").write_text(json.dumps(outcome))
    sys.exit(int(os.environ["SECOND_EXIT_CODE"]))
heartbeat = subprocess.Popen([sys.executable, "heartbeat.py", "heartbeat.log"])
(root / "heartbeat.pid").write_text(str(heartbeat.pid))
# The first attempt must outlast the step's timeout on any machine.
time.sleep(float(os.environ["SECOND_DELAY"]) if attempts == 2 else 30)
outcome = {"attempts": attempts, "exit_code": 0}
(root / "operation-outcome.json").write_text(json.dumps(outcome))
print(json.dumps(outcome))
heartbeat.terminate()
heartbeat.wait(timeout=5)
