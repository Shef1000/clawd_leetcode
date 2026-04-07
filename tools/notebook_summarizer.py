"""notebook_summarizer.py

Utilities to extract your notes from the LeetCode .ipynb notebooks.

We intentionally do NOT scrape LeetCode; we summarize *your* learning:
- learning topic
- your attempt notes
- bugs
- flashcards / takeaways

Assumptions about notebook structure:
- Markdown headings like "## Learning topic", "## My attempt notes"
- You may write bullets under those.

Usage:
  python3 notebook_summarizer.py --week week01_frequency_hash
  python3 notebook_summarizer.py --since-days 2
  python3 notebook_summarizer.py --current-week

Outputs JSON to stdout.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, time
from pathlib import Path
from typing import Any

from zoneinfo import ZoneInfo

BASE = Path("/Users/sheilafehring/clawd/lobster_leetcode")


@dataclass
class NotebookSummary:
    path: str
    title: str | None
    url: str | None
    learning_topic: str | None
    attempt_notes: str | None
    hints: list[str]
    updated_at: str | None


def _load_ipynb(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def _cell_text(cell: dict[str, Any]) -> str:
    src = cell.get("source", [])
    if isinstance(src, list):
        return "".join(src)
    return str(src)


def _extract_section(md: str, header: str) -> str | None:
    # naive markdown section extractor
    lines = md.splitlines()
    out: list[str] = []
    in_section = False
    target = header.strip().lower()
    for line in lines:
        if line.strip().lower().startswith("## "):
            in_section = line.strip().lower() == f"## {target}"
            if in_section:
                out = []
            continue
        if in_section:
            # stop if a new header appears (### or ##)
            if line.strip().startswith("#"):
                break
            out.append(line)
    text = "\n".join(out).strip()
    return text or None


def summarize_notebook(path: Path) -> NotebookSummary:
    nb = _load_ipynb(path)
    md = "\n\n".join(
        _cell_text(c) for c in nb.get("cells", []) if c.get("cell_type") == "markdown"
    )

    title = None
    url = None

    for line in md.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        if line.startswith("URL:") and not url:
            url = line.split("URL:", 1)[1].strip()

    learning_topic = _extract_section(md, "Learning topic")
    attempt_notes = _extract_section(md, "My attempt notes")

    # If attempt_notes is just the default template with no real content, treat as empty.
    if attempt_notes:
        cleaned_lines: list[str] = []
        for line in attempt_notes.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.lower().startswith("- plan"):
                continue
            if s.lower().startswith("- bugs"):
                continue
            if s.lower().startswith("- final takeaway"):
                continue
            cleaned_lines.append(line)
        attempt_notes = "\n".join(cleaned_lines).strip() or None

    # hints are in a section "## 3 hints" with lines like "1) ..."
    hints_text = _extract_section(md, "3 hints") or ""
    hints: list[str] = []
    for line in hints_text.splitlines():
        line = line.strip()
        if not line:
            continue
        # remove leading "1)" etc
        if ")" in line[:4]:
            try:
                _, rest = line.split(")", 1)
                line = rest.strip()
            except ValueError:
                pass
        hints.append(line)

    st = path.stat()
    updated_at = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")

    return NotebookSummary(
        path=str(path),
        title=title,
        url=url,
        learning_topic=learning_topic,
        attempt_notes=attempt_notes,
        hints=hints,
        updated_at=updated_at,
    )


def notebooks_for_week(week: str) -> list[Path]:
    nb_dir = BASE / week / "notebooks"
    if not nb_dir.exists():
        return []
    return sorted(nb_dir.glob("*.ipynb"))


def notebooks_since(days: int) -> list[Path]:
    cutoff = datetime.now() - timedelta(days=days)
    out: list[Path] = []
    for p in BASE.glob("week*/notebooks/*.ipynb"):
        if datetime.fromtimestamp(p.stat().st_mtime) >= cutoff:
            out.append(p)
    return sorted(out)


def notebooks_current_week(tz: str = "America/Los_Angeles", week_start: str = "mon") -> list[Path]:
    """Return notebooks modified since the start of the current week in the given timezone.

    week_start: "mon" or "sun"
    """
    zone = ZoneInfo(tz)
    now = datetime.now(tz=zone)

    if week_start not in {"mon", "sun"}:
        raise ValueError("week_start must be 'mon' or 'sun'")

    # Python: Monday=0 ... Sunday=6
    if week_start == "mon":
        delta_days = now.weekday()
    else:  # sun
        delta_days = (now.weekday() + 1) % 7

    start_date = (now.date() - timedelta(days=delta_days))
    start = datetime.combine(start_date, time.min, tzinfo=zone)

    out: list[Path] = []
    for p in BASE.glob("week*/notebooks/*.ipynb"):
        mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=zone)
        if mtime >= start:
            out.append(p)
    return sorted(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", help="e.g. week01_frequency_hash")
    ap.add_argument("--since-days", type=int, help="include notebooks modified in last N days")
    ap.add_argument(
        "--current-week",
        action="store_true",
        help="include notebooks modified since the start of the current week (default week start: Monday, PT)",
    )
    ap.add_argument(
        "--week-start",
        choices=["mon", "sun"],
        default="mon",
        help="week start day for --current-week (default: mon)",
    )
    ap.add_argument(
        "--tz",
        default="America/Los_Angeles",
        help="timezone used for --current-week (default: America/Los_Angeles)",
    )
    args = ap.parse_args()

    paths: list[Path] = []
    if args.week:
        paths = notebooks_for_week(args.week)
    elif args.since_days is not None:
        paths = notebooks_since(args.since_days)
    elif args.current_week:
        paths = notebooks_current_week(tz=args.tz, week_start=args.week_start)
    else:
        ap.error("Provide --week, --since-days, or --current-week")

    summaries = [asdict(summarize_notebook(p)) for p in paths]
    print(json.dumps({"count": len(summaries), "notebooks": summaries}, indent=2))


if __name__ == "__main__":
    main()
