"""medical_bills_report.py

Generate an index of likely medical bills/receipts from Gmail threads.

Inputs:
  - A CSV like out/medical_receipts_all_time/index.csv created by collect_medical_receipts.py

Outputs:
  - A CSV report with:
      date, where/from, subject, amount (best-effort), paid_flag (best-effort),
      thread_url, attachments, download_dir

This is heuristic: it cannot guarantee correctness; it is meant to reduce manual work.

Usage:
  python3 medical_bills_report.py \
    --in-csv /path/to/index.csv \
    --out-csv /path/to/report.csv
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from pathlib import Path
from typing import Any, Iterable

ACCOUNT = "sheilafehring@gmail.com"

MONEY_RE = re.compile(r"\$\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{2})?|[0-9]+(?:\.[0-9]{2})?)")
PAID_RE = re.compile(r"\b(paid|payment\s+received|payment\s+confirmation|thank\s+you\s+for\s+your\s+payment|receipt|successfully\s+paid)\b", re.I)


def run_json(cmd: list[str]) -> Any:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or f"command failed: {' '.join(cmd)}")
    return json.loads(p.stdout)


def run_text(cmd: list[str]) -> str:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or f"command failed: {' '.join(cmd)}")
    return p.stdout.strip()


def b64url_decode(data: str) -> bytes:
    # Gmail uses base64url without padding
    data = data.replace("-", "+").replace("_", "/")
    pad = "=" * ((4 - (len(data) % 4)) % 4)
    return base64.b64decode(data + pad)


def extract_text_from_payload(payload: dict[str, Any]) -> str:
    """Recursively extract text/plain and text/html from a Gmail message payload."""
    out: list[str] = []

    def walk(part: dict[str, Any]) -> None:
        mime = (part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        data = body.get("data")
        if data and mime in {"text/plain", "text/html"}:
            try:
                txt = b64url_decode(data).decode("utf-8", errors="replace")
            except Exception:
                txt = ""
            if mime == "text/html":
                # crude HTML strip
                txt = re.sub(r"<style[\s\S]*?</style>", " ", txt, flags=re.I)
                txt = re.sub(r"<script[\s\S]*?</script>", " ", txt, flags=re.I)
                txt = re.sub(r"<[^>]+>", " ", txt)
                txt = unescape(txt)
            out.append(txt)

        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    return "\n".join(out)


def best_amount(text: str) -> str | None:
    """Pick an amount candidate from text.

    Heuristic: prefer amounts near 'paid/payment' if possible; else pick the largest amount found.
    """
    if not text:
        return None

    # windowed search near paid keywords
    for m in PAID_RE.finditer(text):
        window = text[max(0, m.start() - 200) : m.end() + 200]
        amts = [a.group(1) for a in MONEY_RE.finditer(window)]
        if amts:
            return amts[0]

    amts = []
    for a in MONEY_RE.finditer(text):
        raw = a.group(1).replace(",", "")
        try:
            amts.append((float(raw), a.group(1)))
        except ValueError:
            pass
    if not amts:
        return None
    amts.sort(reverse=True)
    return amts[0][1]


def paid_flag(text: str) -> bool:
    return bool(text and PAID_RE.search(text))


def gmail_thread_url(thread_id: str) -> str:
    # gog prints https://mail.google.com/mail/u/0/#inbox/<threadId>
    return run_text(["gog", "gmail", "url", thread_id, "--account", ACCOUNT])


def thread_messages(thread_id: str) -> list[dict[str, Any]]:
    data = run_json(["gog", "gmail", "thread", "get", thread_id, "--account", ACCOUNT, "--json"])
    return (data.get("thread") or {}).get("messages") or []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-csv", required=True)
    ap.add_argument("--out-csv", required=True)
    args = ap.parse_args()

    in_path = Path(args.in_csv)
    out_path = Path(args.out_csv)

    rows = list(csv.DictReader(in_path.open()))

    out_rows: list[dict[str, Any]] = []

    for r in rows:
        tid = r.get("thread_id") or ""
        if not tid:
            continue

        attachments = (r.get("attachments") or "").strip()
        has_attachments = bool(attachments)

        # Determine whether we likely have an actual receipt/bill attachment vs just logos/images.
        receiptish_re = re.compile(r"(receipt|invoice|statement|eob|explanation|bill|paid|payment|itemized|superbill)", re.I)
        pdf_re = re.compile(r"\.pdf$", re.I)
        filenames = [a.strip() for a in attachments.split(";") if a.strip()]
        has_receipt_attachment = any(receiptish_re.search(fn) for fn in filenames) or any(pdf_re.search(fn) for fn in filenames)

        amount = None
        paid = None
        evidence = None
        url = None

        # If we don't have a receipt-like attachment, try to extract amount/paid info from the email body.
        if (not has_attachments) or (not has_receipt_attachment):
            try:
                msgs = thread_messages(tid)
                combined_text = "\n\n".join(
                    extract_text_from_payload((m.get("payload") or {})) for m in msgs
                )
                combined_text = re.sub(r"\s+", " ", combined_text)
                amount = best_amount(combined_text)
                paid = paid_flag(combined_text)
                if amount or paid:
                    evidence = combined_text[:300]
            except Exception as e:
                evidence = f"ERROR parsing thread: {e}"

        try:
            url = gmail_thread_url(tid)
        except Exception:
            url = ""

        out_rows.append(
            {
                "date": r.get("date") or "",
                "from": r.get("from") or "",
                "subject": r.get("subject") or "",
                "amount_usd": amount or "",
                "paid_flag": "yes" if paid else ("no" if paid is not None else ""),
                "thread_url": url or "",
                "has_attachments": "yes" if has_attachments else "no",
                "has_receipt_attachment": "yes" if has_receipt_attachment else "no",
                "attachments": attachments,
                "download_dir": r.get("download_dir") or "",
                "evidence_snippet": evidence or "",
            }
        )

    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "date",
                "from",
                "subject",
                "amount_usd",
                "paid_flag",
                "thread_url",
                "has_attachments",
                "has_receipt_attachment",
                "attachments",
                "download_dir",
                "evidence_snippet",
            ],
        )
        w.writeheader()
        w.writerows(out_rows)

    print(json.dumps({"in": str(in_path), "out": str(out_path), "rows": len(out_rows)}, indent=2))


if __name__ == "__main__":
    main()
