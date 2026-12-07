"""Turn eval/ci_config.json into environment variables for the live-eval CI job."""

import json
import subprocess
import sys

c = json.load(open("eval/ci_config.json"))
model = c["model"]
if model == "auto":
    model = subprocess.run(
        [sys.executable, "scripts/pick_gemini_model.py"], check=True, capture_output=True, text=True
    ).stdout.strip()
for k, v in {
    "TRADECHAT_MODEL": model,
    "TRADECHAT_RPM": c["rpm"],
    "TRADECHAT_CONCURRENCY": c["concurrency"],
    "FUT_DATA": c["futures"]["data"],
    "FUT_LIMIT": c["futures"]["limit"],
    "TRADECHAT_THINKING_BUDGET": c.get("thinking_budget", ""),
    "TRADECHAT_TIMEOUT": c.get("timeout", 90),
    "DIAGNOSE": str(c.get("diagnose", False)).lower(),
    "PHY_DATA": c["physical"]["data"],
    "PHY_LIMIT": c["physical"]["limit"],
    "BOOK_N": c["book"]["n"],
}.items():
    print(f"{k}={v}")
