#!/usr/bin/env python3
"""x402 seller preflight: check any x402 endpoint before your agent pays it.

1. Free: requests the endpoint unpaid and reads its 402 quote (price, token, network, payee).
2. $0.05 over x402: buys the payee's 30-day record from the Blockchain IQ x402 Conformance
   Index (daily grade A-F, score, rank, uptime, grade changes) and gives a verdict.

Exit code: 0 = PASS, 11 = CAUTION (or payee not in the index), 12 = AVOID,
2 = error (nothing paid), 1 = error after a payment settled.

  python preflight.py https://example.com/paid/resource
  python preflight.py URL --method POST          # endpoints that only quote on POST
  python preflight.py --payto 0xABC... --network eip155:8453   # skip the probe
  python preflight.py URL --json
  python preflight.py URL --quote                # probe + price of the check; nothing is paid
"""
import argparse
import json
import urllib.error
import urllib.request

import biq_x402

# v1 network names -> CAIP-2 ids
V1_NETWORKS = {"base": "eip155:8453", "base-sepolia": "eip155:84532", "polygon": "eip155:137",
               "ethereum": "eip155:1", "arbitrum": "eip155:42161", "optimism": "eip155:10",
               "avalanche": "eip155:43114", "solana": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"}
# Well-known USDC contracts (6 decimals), lowercased
USDC = {"0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": "USDC (Base)",
        "0x036cbd53842c5426634e7929541ec2318f3dcf7e": "USDC (Base Sepolia, test)",
        "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359": "USDC (Polygon)",
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "USDC (Ethereum)",
        "0xaf88d065e77c8cc2239327c5edb3a432268e5831": "USDC (Arbitrum)",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v".lower(): "USDC (Solana)"}


def probe(url, method):
    """Unpaid request to `url`; returns the list of payment options it quotes (free, nothing signed)."""
    data = b"{}" if method == "POST" else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": biq_x402.UA, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raise biq_x402.BIQError(f"{url} answered HTTP {r.status} unpaid: it did not ask for an x402 payment")
    except urllib.error.HTTPError as e:
        st, hd, body = e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise biq_x402.BIQError(f"cannot reach {url}: {getattr(e, 'reason', e)}")
    if st != 402:
        raise biq_x402.BIQError(f"{url} answered HTTP {st}, not 402: not an x402 quote (try --method POST?)")
    quote = biq_x402.decode_header(hd.get("payment-required", ""))
    if quote is None:
        try:
            quote = json.loads(body)
        except ValueError:
            quote = None
    if not isinstance(quote, dict) or not isinstance(quote.get("accepts"), list) or not quote["accepts"]:
        raise biq_x402.BIQError(f"{url} answered 402 but its quote has no 'accepts' list (non-conforming x402)")
    return quote.get("x402Version"), [normalize(a) for a in quote["accepts"] if isinstance(a, dict)]


def normalize(a):
    net = a.get("network", "")
    net = V1_NETWORKS.get(net, net)
    amount = a.get("amount", a.get("maxAmountRequired"))
    asset = str(a.get("asset", ""))
    label = USDC.get(asset.lower())
    price = f"${int(amount) / 1e6:g}" if label and str(amount).isdigit() else f"{amount} units of {asset}"
    return {"scheme": a.get("scheme"), "network": net, "asset": asset, "assetLabel": label or "unknown token",
            "amount": amount, "price": price, "payTo": a.get("payTo")}


def verdict(history):
    """PASS / CAUTION / AVOID from a seller-history response body, with the reasons."""
    d = history.get("data") or {}
    days = d.get("days") or []
    s = d.get("summary") or {}
    latest = s.get("latest") or (days[-1] if days else {})
    last = days[-1] if days else {}
    grade, uptime = latest.get("grade"), last.get("uptime7d")
    reasons, notes = [], []
    week_ago = days[-7].get("grade") if len(days) >= 7 else None
    if grade == "F":
        reasons.append("latest grade F: its endpoints did not return a valid x402 quote on the probe day")
    elif grade in ("D", "C"):
        reasons.append(f"latest grade {grade}: partial x402 conformance")
    if isinstance(uptime, (int, float)) and uptime < 0.9:
        reasons.append(f"7-day uptime {uptime:.0%} (under 90%)")
    if week_ago and grade and grade > week_ago:
        reasons.append(f"grade fell from {week_ago} to {grade} over the last 7 days")
    recent = {x.get("day") for x in days[-7:]}
    changes = [c for c in s.get("gradeChanges") or [] if c.get("day") in recent]
    if changes:
        notes.append("grade changes in the last 7 days: " + ", ".join(f"{c.get('from')}->{c.get('to')} on {c['day']}" for c in changes))
    if len(days) < 7:
        reasons.append(f"only {len(days)} day(s) of history")
    v = "AVOID" if grade == "F" else ("PASS" if not reasons and grade in ("A", "B") else "CAUTION")
    return {"verdict": v, "grade": grade, "score": latest.get("score"), "rank": latest.get("rank"),
            "uptime7d": uptime, "valid402Share": last.get("valid402Share"), "daysOfHistory": len(days),
            "firstSeenDay": d.get("firstSeenDay"), "bestScore": s.get("bestScore"), "worstScore": s.get("worstScore"),
            "gradeChanges": s.get("gradeChanges") or [], "reasons": reasons, "notes": notes}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?", help="the x402 endpoint you are about to pay")
    ap.add_argument("--method", choices=("GET", "POST"), default="GET", help="method for the unpaid probe (default GET)")
    ap.add_argument("--payto", help="check this payee directly instead of probing a URL")
    ap.add_argument("--network", default="eip155:8453", help="CAIP-2 network for --payto (default Base)")
    ap.add_argument("--days", type=int, default=30, help="days of history, 1-90 (default 30)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quote", action="store_true", help="probe and show prices only; do not pay")
    a = ap.parse_args()
    if not (a.url or a.payto) or not 1 <= a.days <= 90:
        ap.error("give an x402 URL or --payto, and --days in 1-90")
    out = {"url": a.url}
    if a.payto:
        payto, network = a.payto, a.network
    else:
        version, options = probe(a.url, a.method)
        out.update({"x402Version": version, "options": options})
        primary = options[0]
        if not primary.get("payTo"):
            raise biq_x402.BIQError("the quote's first option has no payTo")
        payto, network = primary["payTo"], primary["network"]
    out.update({"payTo": payto, "network": network})
    try:
        body, receipt = biq_x402.get("/x402-seller-history", {"payTo": payto, "network": network, "days": a.days},
                                     quote_only=a.quote)
    except biq_x402.BIQError as e:
        if e.status != 404:
            raise
        body, receipt = None, None
        out.update({"verdict": "CAUTION", "reasons": ["payee not in the Blockchain IQ x402 index (never listed "
                                                      "in a public directory, or on an unindexed network); not charged"]})
    if a.quote:
        out["checkPrice"] = receipt["usd"]
    elif body is not None:
        out.update(verdict(body))
        out["receipt"] = receipt
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        if out.get("options"):
            print(f"Quote from {a.url} (x402 v{out['x402Version']}):")
            for o in out["options"]:
                print(f"  {o['scheme']} {o['network']} {o['price']} [{o['assetLabel']}] -> {o['payTo']}")
        if a.quote:
            print(f"The conformance check costs {out['checkPrice']} USDC on Base. Nothing was paid.")
            return 0
        print(f"Payee {payto} on {network}")
        up = out.get("uptime7d")
        print(f"{out['verdict']}" + (f": grade {out['grade']}, score {out['score']}, rank {out['rank']}, "
                                     f"7-day uptime {'n/a' if up is None else format(up, '.0%')}, "
                                     f"{out['daysOfHistory']} day(s) of history" if out.get("grade") else ""))
        for r in out.get("reasons") or []:
            print(f"  - {r}")
        for n in out.get("notes") or []:
            print(f"  note: {n}")
        print("A conformance grade describes how the seller's endpoints answered the x402 handshake; "
              "it is not a rating of its data or safety.")
    return {"PASS": 0, "CAUTION": 11, "AVOID": 12}[out.get("verdict", "PASS")] if not a.quote else 0


if __name__ == "__main__":
    biq_x402.run(main)
