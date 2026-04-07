"""collect_medical_receipts.py

Best-effort Gmail receipt collector.

Goal: download attachments for (likely) medical bills/receipts and write an index CSV.

NOTE: Gmail search is heuristic; you'll likely want to review the index and delete false positives.

Usage:
  python3 collect_medical_receipts.py --out-dir /path/to/folder

Requires:
  - gog CLI authenticated for Gmail
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


ACCOUNT = "sheilafehring@gmail.com"

# Narrow-ish provider keywords; adjust as needed.
PROVIDER_FROM_TERMS = [
    "kaiser",
    "kp.org",
    "mychart",
    "labcorp",
    "questdiagnostics",
    "quest",
    "walgreens",
    "cvs",
    "cvs.com",
    "express-scripts",
    "anthem",
    "blueshield",
    "blue shield",
    "aetna",
    "cigna",
    "unitedhealth",
    "uhc",
    "deltadental",
    "delta dental",
    "metlife",
    "stanfordhealth",
    "sutterhealth",
    "ucsfhealth",
]

BILLING_TERMS = [
    "bill",
    "billing",
    "invoice",
    "statement",
    "receipt",
    "eob",
    "explanation of benefits",
    "payment received",
    "paid",
]

MEDICAL_CONTEXT_TERMS = [
    "patient",
    "medical",
    "health",
    "clinic",
    "hospital",
    "pharmacy",
    "dental",
    "dentist",
    "vision",
    "optometry",
    "urgent care",
    "copay",
]

# Common non-medical false positives seen in inboxes.
NEGATIVE_TERMS = [
    "-pitch",
    "-deck",
    "-seed",
    "-round",
    "-intro",
    "-itinerary",
    "-ticket",
    "-flight",
    "-groupon",
]


@dataclass
class ThreadHit:
    thread_id: str
    date: str | None
    from_: str | None
    subject: str | None


def run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return p.stdout


def gog_search_threads(query: str, max_per_page: int = 100) -> list[ThreadHit]:
    hits: list[ThreadHit] = []
    page: str | None = None

    while True:
        cmd = [
            "gog",
            "gmail",
            "search",
            query,
            "--account",
            ACCOUNT,
            "--json",
            "--max",
            str(max_per_page),
        ]
        if page:
            cmd += ["--page", page]

        data = json.loads(run(cmd))
        for t in data.get("threads", []) or []:
            hits.append(
                ThreadHit(
                    thread_id=t.get("id"),
                    date=t.get("date"),
                    from_=t.get("from"),
                    subject=t.get("subject"),
                )
            )

        page = data.get("nextPageToken")
        if not page:
            break

    return hits


def safe_slug(s: str, max_len: int = 80) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9\-\s_]+", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    return s[:max_len].strip("-") or "thread"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True, help="Folder to download receipts into")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    queries: list[str] = []

    # Query A: provider-focused
    from_q = " OR ".join(f"{t}" for t in PROVIDER_FROM_TERMS)
    bill_q = " OR ".join(f"\"{t}\"" if " " in t else t for t in BILLING_TERMS)
    queries.append(f"has:attachment ({bill_q}) (from:({from_q}) OR ({from_q}))")

    # Query B: generic billing + medical context
    med_q = " OR ".join(f"\"{t}\"" if " " in t else t for t in MEDICAL_CONTEXT_TERMS)
    queries.append(f"has:attachment ({bill_q}) ({med_q})")

    # Add negative terms to both
    neg = " ".join(NEGATIVE_TERMS)
    queries = [q + " " + neg for q in queries]

    all_hits: dict[str, ThreadHit] = {}
    for q in queries:
        for hit in gog_search_threads(q):
            if hit.thread_id:
                all_hits.setdefault(hit.thread_id, hit)

    # Write index
    index_path = out_dir / "index.csv"

    rows: list[dict[str, Any]] = []

    for tid, hit in sorted(all_hits.items(), key=lambda kv: (kv[1].date or "", kv[0])):
        subj = hit.subject or ""
        subdir = out_dir / f"{hit.date or 'unknown-date'}__{tid}__{safe_slug(subj)}"
        subdir.mkdir(parents=True, exist_ok=True)

        # List attachments (for index)
        try:
            att_json = run([
                "gog",
                "gmail",
                "thread",
                "attachments",
                tid,
                "--account",
                ACCOUNT,
                "--json",
            ])
            att = json.loads(att_json).get("attachments", []) or []
        except subprocess.CalledProcessError:
            att = []

        # Download attachments
        try:
            run([
                "gog",
                "gmail",
                "thread",
                "attachments",
                tid,
                "--account",
                ACCOUNT,
                "--download",
                "--out-dir",
                str(subdir),
            ])
        except subprocess.CalledProcessError as e:
            # Keep going; record error.
            rows.append(
                {
                    "thread_id": tid,
                    "date": hit.date,
                    "from": hit.from_,
                    "subject": hit.subject,
                    "attachments": "",
                    "download_dir": str(subdir),
                    "error": str(e),
                }
            )
            continue

        filenames = [a.get("filename") for a in att if a.get("filename")]
        rows.append(
            {
                "thread_id": tid,
                "date": hit.date,
                "from": hit.from_,
                "subject": hit.subject,
                "attachments": "; ".join(filenames),
                "download_dir": str(subdir),
                "error": "",
            }
        )

    with index_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "thread_id",
                "date",
                "from",
                "subject",
                "attachments",
                "download_dir",
                "error",
            ],
        )
        w.writeheader()
        w.writerows(rows)

    summary = {
        "out_dir": str(out_dir),
        "threads": len(all_hits),
        "index": str(index_path),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
