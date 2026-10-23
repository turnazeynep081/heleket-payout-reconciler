#!/usr/bin/env python3
"""Reconciles the payout/list export and webhook deliveries against the
local journal (``payouts/ledger.csv``), kept as-is.

A run is deterministic and ends with ``Result: PASS`` when every
difference between the journal and the provider history is explained by
a documented rule. The script uses only the standard library, touches no
external system and writes no file.

Amount semantics: ``merchant_amount`` is the debited amount net of
commission; comparing a journal row against the requested ``amount`` is
only valid as a debit check. The commission split is read off this
dataset — it is not a universal fee rule.

Usage:
    python reconcile_payouts.py
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import json
import sys
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PAYOUTS = Path(__file__).resolve().parent / "payouts"

# Signing key of the payout fixtures, published with the dataset.
SIGNING_KEY = "b41d8f6c2a97e3501d4f8c6b3e09a752"

PAID = "paid"
# Closed without a payout; a payout may also fail without being final yet.
NOFUNDS_STATUSES = ("fail", "cancel", "system_fail")

# finding kinds covered by the documented rules
EXPLAINED_KINDS = {
    "duplicate_journal_rows",
    "journal_closed_open_payout",
    "fee_in_merchant_amount",
}


def canonical_json(payload: dict) -> str:
    """Serialize a webhook payload the way the signing scheme expects."""
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def expected_sign(payload: dict) -> str:
    """Heleket-style webhook signature: md5(base64(json) + api_key)."""
    encoded = base64.b64encode(canonical_json(payload).encode("utf-8")).decode("ascii")
    return hashlib.md5((encoded + SIGNING_KEY).encode("utf-8")).hexdigest()


def load_payout_list() -> list[dict]:
    with (PAYOUTS / "payout-list.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_deliveries() -> list[dict]:
    deliveries = []
    with (PAYOUTS / "webhook-deliveries.ndjson").open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            deliveries.append(json.loads(line))
    return deliveries


def load_journal() -> list[dict]:
    with (PAYOUTS / "ledger.csv").open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def money(value: str) -> Decimal:
    return Decimal(str(value or "0"))


def fmt(value) -> str:
    return "-" if value in (None, "") else str(value)


def main() -> int:
    payouts = load_payout_list()
    deliveries = load_deliveries()
    journal = load_journal()

    print("Payout Reconciliation - offline check of the archived payout fixtures")
    print(f"Input: {len(payouts)} payouts, {len(deliveries)} webhook deliveries, "
          f"{len(journal)} journal rows")
    print()

    # verify every delivery signature
    print("Signature verification")
    bad_signs = 0
    for delivery in deliveries:
        if not hmac.compare_digest(delivery.get("sign") or "", expected_sign(delivery["payload"])):
            bad_signs += 1
            print(f"    FAIL {delivery['event_id']} signature mismatch")
    print(f"    ok {len(deliveries) - bad_signs}/{len(deliveries)} deliveries carry "
          f"md5(base64(json) + signing key) signatures")
    print()

    # dedupe deliveries at the order level
    print("Delivery dedupe")
    finalised_orders: set[str] = set()
    deliveries_per_order: dict[str, int] = {}
    duplicates = 0
    for delivery in deliveries:
        payload = delivery["payload"]
        if not hmac.compare_digest(delivery.get("sign") or "", expected_sign(payload)):
            print(f"    {payload['order_id']}  event {delivery['event_id']}  -> skipped: invalid signature")
            continue
        order_id = payload["order_id"]
        is_final = bool(payload["is_final"])
        state = f"{payload['status']} is_final={str(is_final).lower()}"
        deliveries_per_order[order_id] = deliveries_per_order.get(order_id, 0) + 1
        if order_id in finalised_orders:
            duplicates += 1
            print(f"    {order_id}  {state:<24} event {delivery['event_id']}  "
                  f"-> skipped: duplicate delivery (fresh event_id, order already finalised)")
        else:
            if is_final:
                finalised_orders.add(order_id)
            print(f"    {order_id}  {state:<24} event {delivery['event_id']}  -> recorded")
    print(f"    {len(deliveries)} deliveries -> {len(deliveries_per_order)} orders, "
          f"{duplicates} duplicate delivery suppressed "
          f"(a retried delivery is not a second payout)")
    print()

    # classify the provider history (payout/list)
    print("Provider history")
    by_order = {p["order_id"]: p for p in payouts}
    closed_paid, closed_nofunds, open_rows = [], [], []
    for payout in payouts:
        order_id = payout["order_id"]
        if payout["status"] == PAID and payout["is_final"]:
            closed_paid.append(order_id)
        elif payout["is_final"]:
            closed_nofunds.append(order_id)
        else:
            open_rows.append(order_id)
    print(f"    payouts total:                 {len(payouts)}")
    print(f"    closed with payout:            {len(closed_paid)}  "
          f"({', '.join(sorted(closed_paid))})")
    nofunds_detail = ", ".join(f"{o} {by_order[o]['status']}" for o in sorted(closed_nofunds))
    open_detail = ", ".join(f"{o} {by_order[o]['status']}" for o in sorted(open_rows))
    print(f"    closed without payout:         {len(closed_nofunds)}  "
          f"({nofunds_detail}, txid absent is normal)")
    print(f"    still open, is_final=false:    {len(open_rows)}  "
          f"({open_detail}, txid absent while open)")
    print()

    # compare the journal with the provider history, keyed by order_id
    print("Journal comparison")
    journal_by_order: dict[str, list[dict]] = {}
    for row in journal:
        journal_by_order.setdefault(row["order_id"], []).append(row)

    findings: list[dict] = []

    def add_finding(kind: str, order_id: str, detail: str) -> None:
        findings.append({"kind": kind, "order_id": order_id, "detail": detail})

    for order_id, rows in journal_by_order.items():
        if len(rows) > 1:
            add_finding(
                "duplicate_journal_rows", order_id,
                f"journal keeps {len(rows)} rows for one order_id")
        row = max(rows, key=lambda r: r["created_at"])
        payout = by_order.get(order_id)
        if payout is None:
            add_finding("journal_row_without_payout", order_id,
                        "journal row has no payout in the provider history")
            print(f"    {order_id}  journal row without provider payout")
            continue
        status = payout["status"]
        is_final = bool(payout["is_final"])
        journal_closed_paid = row["status"] == PAID and row["is_final"].lower() == "true"
        if not is_final:
            if journal_closed_paid:
                add_finding(
                    "journal_closed_open_payout", order_id,
                    f"journal closed the row as paid, provider still shows "
                    f"status={status} is_final=false, txid absent")
                print(f"    {order_id}  journal closed as paid, provider "
                      f"{status} is_final=false (row stays open)")
            else:
                print(f"    {order_id}  ok (still open: {status}, is_final=false, "
                      f"txid absent while open)")
        elif status == PAID:
            if not journal_closed_paid:
                add_finding(
                    "payout_not_booked", order_id,
                    f"provider shows paid is_final=true, journal row is not closed as paid")
                print(f"    {order_id}  paid payout not booked as paid in journal")
                continue
            debit = money(payout["merchant_amount"])
            booked = money(row["merchant_amount"])
            if booked == debit:
                print(f"    {order_id}  ok (paid, merchant_amount matches journal)")
            elif booked == money(payout["amount"]) and debit < money(payout["amount"]):
                fee = money(payout["amount"]) - debit
                add_finding(
                    "fee_in_merchant_amount", order_id,
                    f"journal booked {booked} at the requested amount, "
                    f"provider debited {debit} ({fee} less)")
                print(f"    {order_id}  journal {booked} vs provider debit {debit} "
                      f"(difference {fee}, read as the provider commission below)")
            else:
                add_finding(
                    "unexplained_amount_difference", order_id,
                    f"journal merchant_amount {booked} matches neither the debit "
                    f"{debit} nor the requested {payout['amount']}")
                print(f"    {order_id}  unexplained amount difference "
                      f"(journal {booked}, provider debit {debit})")
            journal_txid = (row["txid"] or "").strip()
            provider_txid = fmt(payout["txid"])
            if journal_txid and payout["txid"] and journal_txid != payout["txid"]:
                add_finding("txid_mismatch", order_id,
                            f"journal txid {journal_txid} != provider txid {provider_txid}")
                print(f"    {order_id}  txid mismatch between journal and provider")
        else:
            if journal_closed_paid:
                add_finding(
                    "payout_failed_journal_paid", order_id,
                    f"provider closed the payout without payment "
                    f"(status={status} is_final=true), journal booked it as paid")
                print(f"    {order_id}  journal booked paid, provider closed "
                      f"without payout ({status})")
            else:
                print(f"    {order_id}  ok (closed without payout: {status}, "
                      f"txid absent is normal)")
    for order_id in by_order:
        if order_id not in journal_by_order:
            add_finding("payout_missing_in_journal", order_id,
                        "payout in the provider history has no journal row")
            print(f"    {order_id}  provider payout missing in journal")
    print()

    # findings and verdict
    print("Findings")
    if not findings:
        print("    no differences between the journal and the provider history")
    else:
        for i, finding in enumerate(findings, start=1):
            if finding["kind"] in EXPLAINED_KINDS:
                if finding["kind"] == "duplicate_journal_rows":
                    rule = ("repeated notification with a fresh event_id; a repeated "
                            "order_id returns the existing payout, not a second one")
                elif finding["kind"] == "journal_closed_open_payout":
                    rule = "is_final=false keeps the row open until the final delivery"
                else:
                    rule = ("merchant_amount is the debit in this dataset and the "
                            "difference matches its commission — a dataset-level "
                            "reading, not a universal fee rule; confirm the split "
                            "against your own export's fee schedule")
                print(f"    {i}. {finding['order_id']}  {finding['detail']}")
                print(f"       -> explained: {rule}")
            else:
                print(f"    {i}. {finding['order_id']}  {finding['detail']}")
                print(f"       -> UNEXPLAINED: no documented rule covers this")
    explained = sum(1 for f in findings if f["kind"] in EXPLAINED_KINDS)
    print(f"    {len(findings)} findings, {explained} explained, "
          f"{len(findings) - explained} unexplained")
    print()
    if bad_signs:
        print("Result: FAIL")
        return 1
    if all(f["kind"] in EXPLAINED_KINDS for f in findings):
        print("Result: PASS")
        return 0
    print("Result: FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main())
