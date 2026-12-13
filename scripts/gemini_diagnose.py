"""Time a minimal Gemini call per candidate model, to find out why calls are slow or failing.

For each candidate it makes one raw REST call, with nothing of ours in the way. Writes
results/diagnose.json and prints a table. Uses GEMINI_API_KEY / GOOGLE_API_KEY.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pick_gemini_model import pick  # noqa: E402

KEY = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
os.environ.setdefault("GOOGLE_API_KEY", KEY or "")
BASE = "https://generativelanguage.googleapis.com/v1beta"


def list_models() -> list[str]:
    """Model names the API key can see."""
    req = urllib.request.Request(f"{BASE}/models?pageSize=200", headers={"x-goog-api-key": KEY})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    return [
        m["name"].split("/", 1)[1]
        for m in data.get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
    ]


def timed(fn):
    """Run a call and return whether it worked, how long it took, and a short result or error."""
    t0 = time.monotonic()
    try:
        out = fn()
        return {"ok": True, "seconds": round(time.monotonic() - t0, 1), "out": str(out)[:120]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "seconds": round(time.monotonic() - t0, 1), "error": f"{type(e).__name__}: {str(e)[:240]}"}


def raw(model: str):
    """Call the Gemini REST API directly, to isolate provider problems."""
    body = json.dumps({"contents": [{"parts": [{"text": "Reply with the single word OK."}]}]}).encode()
    req = urllib.request.Request(
        f"{BASE}/models/{model}:generateContent",
        data=body,
        method="POST",
        headers={"x-goog-api-key": KEY, "content-type": "application/json"},
    )
    data = json.load(urllib.request.urlopen(req, timeout=120))
    return data["candidates"][0]["content"]["parts"][0].get("text"), data.get("usageMetadata")


def main() -> None:
    """Run each check for each candidate model and print a table."""
    names = list_models()
    flash = sorted(n for n in names if "flash" in n)
    chosen = pick(names)
    lite = pick([n for n in names if "lite" in n]) if any("lite" in n for n in names) else None
    candidates = [
        m for m in dict.fromkeys([chosen, lite, "gemini-flash-latest"]) if m and m in names + ["gemini-flash-latest"]
    ]
    report = {"flash_models": flash, "results": {}}
    for m in candidates:
        r = {
            "raw_rest": timed(lambda m=m: raw(m)),
        }
        report["results"][m] = r
        for k, v in r.items():
            print(f"{m:32} {k:24} {'OK ' if v['ok'] else 'ERR'} {v['seconds']:6}s {v.get('out', v.get('error'))}")
    Path("results").mkdir(exist_ok=True)
    Path("results/diagnose.json").write_text(json.dumps(report, indent=2))
    print("flash models:", ", ".join(flash))


if __name__ == "__main__":
    main()
