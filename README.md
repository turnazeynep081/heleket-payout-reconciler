# heleket-payout-reconciler

Standalone reconciliation of Heleket merchant payout history against a
finance journal. Extracted from the larger
[heleket-invoice-archive](https://github.com/turnazeynep081/heleket-invoice-archive)
project so the payout check can run without the invoice-side fixtures.

The payout records under `payouts/` are vendored from the 2025-04-18 export
of that project (provider history, payout notifications, and the finance
journal as-is, with its discrepancies).

## What it checks

- Webhook notification signatures (`md5(base64(json) + api_key)`).
- Delivery dedupe at the order level (fresh `event_id` on an already
  finalised order is a duplicate, not a new payout).
- The journal against the provider history: rows closed as paid while
  `is_final` is `false` and `txid` is absent, `merchant_amount` mismatches,
  and duplicate `order_id` bookings.

Run from the repository root (Python 3.10+, standard library only):

```bash
python reconcile_payouts.py
```

The inputs are the vendored dataset, not a live connection — the script
reads only the files under `payouts/` (that is the point of the offline
example); point it at your own `payout/list` export for live data. The
signing key it verifies with is the one the fixtures were published with,
not a live secret.

The journal contains three classes of discrepancies; the script explains
each of them and ends with a verdict when every difference is accounted
for. The verdict counts explained discrepancy classes as expected — adapt
the classification policy to your own journal rules before trusting the
output unchanged.

## Status semantics used

- `process` / `check` with `is_final: false` — pending; keep the ledger row
  open and refresh through the payout info endpoint.
- A missing `txid` does not imply failure: internal P2P payouts and failed
  payouts are both documented without a blockchain hash.
- `merchant_amount` is the merchant balance debit including commission;
  compare it against the journal, not against `amount`. The commission
  split is read off this dataset — `merchant_amount < amount` is a
  signature worth explaining, not a universal fee rule.

Positioning: this is a ledger-level reconciliation (journal vs provider
history, `is_final` semantics, duplicate bookings) — for a simple
single-payout API lookup, the official SDK's
`examples/08_get_payout_info.py` is the right starting point; this tool
adds the ledger comparison layer on top.

See the parent project for the invoice-side flow and the archived dataset. The staging gateway behind it is still online: https://heleket-invoice-archive.net — invoice creation via /?mode=admin.
Dataset-level findings from the export — duplicate webhook deliveries,
rows closed while not final — are documented in the
[heleket-invoice-archive issues](https://github.com/turnazeynep081/heleket-invoice-archive/issues).

MIT license.
