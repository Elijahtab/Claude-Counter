"""
Authoritative usage source: hits Claude Code's own `/api/oauth/usage` endpoint
with the OAuth access token from macOS Keychain. Returns utilization
percentages (0-100) and reset timestamps for the 5-hour and 7-day windows
— same data the interactive `/usage` dashboard shows.

On first run, macOS prompts once for keychain access. Click "Always Allow"
to silence future prompts.

Anthropic exposes utilization as a percentage, not raw token counts, so the
HUD shows percentages + reset countdowns. There's no public way to get the
absolute token totals.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field
from datetime import datetime, timezone

KEYCHAIN_SERVICE = "Claude Code-credentials"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
BETA_HEADER = "oauth-2025-04-20"
CLAUDE_CODE_VERSION = "2.1.132"


class UsageFetchError(Exception):
    pass


@dataclass
class Window:
    utilization: float           # 0-100
    resets_at: float | None      # unix epoch seconds, or None


@dataclass
class UsageSnapshot:
    five_hour: Window
    seven_day: Window
    seven_day_opus: Window | None = None
    seven_day_sonnet: Window | None = None
    seven_day_fable: Window | None = None
    fetched_at: float = field(default_factory=time.time)


def _parse_iso(s: str | None) -> float | None:
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError):
        return None


def _read_keychain_token() -> str:
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, timeout=15,
        )
    except FileNotFoundError as e:
        raise UsageFetchError(f"`security` CLI not found: {e}")
    except subprocess.TimeoutExpired:
        raise UsageFetchError("Keychain read timed out (Allow dialog pending?)")
    if out.returncode != 0:
        raise UsageFetchError(
            f"Keychain entry '{KEYCHAIN_SERVICE}' not found "
            f"(rc={out.returncode}): {out.stderr.strip() or 'no stderr'}"
        )
    raw = (out.stdout or "").strip()
    if not raw:
        raise UsageFetchError("Keychain returned empty value")
    if raw.startswith("{"):
        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError as e:
            raise UsageFetchError(f"Keychain JSON parse failed: {e}")
        for key in ("accessToken", "access_token", "token", "oauth_token"):
            v = envelope.get(key)
            if isinstance(v, str) and v:
                return v
        for v in envelope.values():
            if isinstance(v, dict):
                for key in ("accessToken", "access_token", "token"):
                    sub = v.get(key)
                    if isinstance(sub, str) and sub:
                        return sub
        raise UsageFetchError(
            f"No recognized token field; keys={list(envelope.keys())}"
        )
    return raw


def _http_get_json(url: str, token: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"claude-code/{CLAUDE_CODE_VERSION}",
            "anthropic-beta": BETA_HEADER,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise UsageFetchError(f"HTTP {e.code} from {url}: {body}")
    except urllib.error.URLError as e:
        raise UsageFetchError(f"Network error: {e.reason}")
    except json.JSONDecodeError as e:
        raise UsageFetchError(f"JSON parse failed: {e}")


def _to_window(node) -> Window | None:
    if not isinstance(node, dict):
        return None
    util = node.get("utilization")
    if util is None:
        return None
    return Window(utilization=float(util), resets_at=_parse_iso(node.get("resets_at")))


def _scoped_window(data: dict, model_name: str) -> Window | None:
    """Per-model weekly limits (e.g. Fable) arrive as `weekly_scoped` entries in
    the `limits` array — carrying `percent`/`resets_at` rather than the top-level
    `utilization` shape — so pull them out by scope display name."""
    limits = data.get("limits")
    if not isinstance(limits, list):
        return None
    for entry in limits:
        if not isinstance(entry, dict):
            continue
        scope = entry.get("scope") or {}
        model = (scope.get("model") or {}) if isinstance(scope, dict) else {}
        if isinstance(model, dict) and model.get("display_name") == model_name:
            pct = entry.get("percent")
            if pct is None:
                return None
            return Window(utilization=float(pct), resets_at=_parse_iso(entry.get("resets_at")))
    return None


def fetch_usage() -> UsageSnapshot:
    token = _read_keychain_token()
    data = _http_get_json(USAGE_URL, token)

    five = _to_window(data.get("five_hour"))
    seven = _to_window(data.get("seven_day"))
    if five is None or seven is None:
        raise UsageFetchError(
            f"Missing five_hour/seven_day in response. Keys: {list(data.keys())}"
        )
    return UsageSnapshot(
        five_hour=five,
        seven_day=seven,
        seven_day_opus=_to_window(data.get("seven_day_opus")),
        seven_day_sonnet=_to_window(data.get("seven_day_sonnet")),
        seven_day_fable=_scoped_window(data, "Fable"),
    )


def format_countdown(reset_ts: float | None, now: float | None = None) -> str:
    if reset_ts is None:
        return ""
    now = now if now is not None else time.time()
    s = int(reset_ts - now)
    if s <= 0:
        return "now"
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


if __name__ == "__main__":
    try:
        snap = fetch_usage()
    except UsageFetchError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"5h:    {snap.five_hour.utilization:5.1f}%   resets in {format_countdown(snap.five_hour.resets_at)}")
    print(f"7d:    {snap.seven_day.utilization:5.1f}%   resets in {format_countdown(snap.seven_day.resets_at)}")
    if snap.seven_day_sonnet:
        print(f"  └ sonnet weekly: {snap.seven_day_sonnet.utilization:.1f}%")
    if snap.seven_day_opus:
        print(f"  └ opus weekly:   {snap.seven_day_opus.utilization:.1f}%")
    if snap.seven_day_fable:
        print(f"  └ fable weekly:  {snap.seven_day_fable.utilization:.1f}%   resets in {format_countdown(snap.seven_day_fable.resets_at)}")
