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
    "RETRIEVAL": str(c.get("retrieval", {}).get("run", False)).lower(),
    "TAGGING": str(c.get("tagging", {}).get("run", False)).lower(),
    "TAGGING_FLAGS": " ".join(
        (["--agent"] if c.get("tagging", {}).get("agent") else [])
        + ([f"--limit {c['tagging']['limit']}"] if c.get("tagging", {}).get("limit") else [])
    ),
    "COMPATIBL": str(c.get("compatibl", {}).get("run", False)).lower(),
    "COMPATIBL_FLAGS": f"--solution {c.get('compatibl', {}).get('solution', 'both')} "
    f"--trials {c.get('compatibl', {}).get('trials', 10)}",
    "RETRIEVAL_AGENT_FLAG": "--agent" if c.get("retrieval", {}).get("agent") else "",
    "TRADECHAT_EMBED_MODEL": c.get("retrieval", {}).get("embed_model", "google_genai:gemini-embedding-001"),
}.items():
    print(f"{k}={v}")
