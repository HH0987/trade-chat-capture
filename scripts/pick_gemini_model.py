"""Print the best current free-tier Gemini Flash model as a model string for TRADECHAT_MODEL.

Model names change often, so CI asks the API which models exist rather than hard-coding one.
Preference: newest stable "flash" (not lite, not preview), then newest flash-lite, then the
"gemini-flash-latest" alias. Reads the key from GEMINI_API_KEY or GOOGLE_API_KEY.

    python scripts/pick_gemini_model.py            -> google_genai:gemini-3.8-flash (for example)
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

EXCLUDE = ("image", "tts", "audio", "live", "embedding", "vision", "thinking", "exp", "native", "computer", "robotics")


def version(name: str) -> tuple:
    """Sort key: the Gemini version number in a model name."""
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return (float(m.group(1)) if m else 0.0, name)


def pick(names: list[str]) -> str:
    """Choose the newest stable Flash model, falling back to Flash-Lite."""
    flash = [n for n in names if "flash" in n and not any(x in n for x in EXCLUDE)]
    stable = [n for n in flash if "lite" not in n and "preview" not in n and "latest" not in n]
    lite = [n for n in flash if "lite" in n and "preview" not in n and "latest" not in n]
    for group in (stable, lite):
        if group:
            return sorted(group, key=version)[-1]
    return "gemini-flash-latest"


def main() -> None:
    """Print the chosen model for the current API key."""
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        sys.exit("GEMINI_API_KEY not set")
    names, token = [], ""
    while True:
        url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200" + (
            f"&pageToken={token}" if token else ""
        )
        req = urllib.request.Request(url, headers={"x-goog-api-key": key})
        data = json.load(urllib.request.urlopen(req, timeout=30))
        names += [
            m["name"].split("/", 1)[1]
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]
        token = data.get("nextPageToken", "")
        if not token:
            break
    print("available:", ", ".join(sorted(n for n in names if "flash" in n)), file=sys.stderr)
    print(f"google_genai:{pick(names)}")


if __name__ == "__main__":
    main()
