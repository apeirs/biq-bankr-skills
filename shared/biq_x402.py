"""Pinned x402 payer for the Blockchain IQ API (USDC on Base, x402 v2 "exact", EIP-3009).

Shared by every skill in this package; each skill folder carries an identical copy so it
installs on its own (tests/test_copies.py keeps the copies in sync).

Flow for one call:
  1. GET the resource unpaid. 200 = free, returned as is. 402 = a price quote.
     Any other status is an error and nothing is signed.
  2. Check the quote against local pins: x402 v2, the resource URL we asked for, scheme
     "exact" on Base mainnet, Circle USDC, Blockchain IQ's payee, a price at or under the
     per-call cap, and today's spend plus this price at or under the daily cap.
  3. Sign one USDC transferWithAuthorization for exactly that price and retry once.
  4. 200 + PAYMENT-RESPONSE = paid; the settlement tx hash is returned and logged.

The private key is read from BIQ_PRIVATE_KEY_FILE or BIQ_PRIVATE_KEY, used only to sign
locally, and never printed, logged or sent.
"""
import base64
import datetime as dt
import json
import os
import pathlib
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

API = "https://www.blockchainiq.co/api/x402/v1"
NETWORK = "eip155:8453"  # Base mainnet
CHAIN_ID = 8453
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"  # Circle USDC on Base
PAY_TO = "0x617dA9383fbA67e86137BC4924b8b7E400fB7C9e"  # Blockchain IQ payee (catalog paymentRails)
BASE_RPC = "https://mainnet.base.org"
HARD_MAX_ATOMIC = 1_000_000  # no setting can raise one call above 1.00 USDC
UA = "biq-bankr-skills/1.0 (+https://github.com/apeirs/biq-bankr-skills)"


class BIQError(Exception):
    """A call failed. `charged` says whether a payment settled before the failure."""

    def __init__(self, msg, charged=False, status=None):
        super().__init__(msg)
        self.charged = charged
        self.status = status


def usd(atomic):
    return f"${Decimal(atomic) / Decimal(10**6):.2f}" if atomic % 10_000 == 0 else f"${Decimal(atomic) / Decimal(10**6)}"


def to_atomic(text, name):
    try:
        v = Decimal(str(text))
    except InvalidOperation:
        raise BIQError(f"{name} must be a number of US dollars, got {text!r}")
    atomic = int(v * 10**6)
    if atomic <= 0:
        raise BIQError(f"{name} must be above zero")
    return atomic


def caps():
    per_call = to_atomic(os.environ.get("BIQ_MAX_USD_PER_CALL", "0.05"), "BIQ_MAX_USD_PER_CALL")
    daily = to_atomic(os.environ.get("BIQ_MAX_USD_PER_DAY", "1.00"), "BIQ_MAX_USD_PER_DAY")
    return min(per_call, HARD_MAX_ATOMIC), daily


def ledger_path():
    return pathlib.Path(os.environ.get("BIQ_LEDGER", pathlib.Path.home() / ".biq-x402" / "receipts.jsonl"))


def spent_today(path=None):
    path = path or ledger_path()
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    total = 0
    try:
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("utc", "").startswith(today):
                total += int(r.get("atomic", 0))
    except FileNotFoundError:
        pass
    return total


def log_receipt(receipt, path=None):
    path = path or ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(receipt) + "\n")


def load_key():
    """Returns the signing account. Errors never include the key."""
    try:
        from eth_account import Account
    except ImportError:
        raise BIQError("eth-account is not installed: run  pip install -r requirements.txt")
    kf = os.environ.get("BIQ_PRIVATE_KEY_FILE")
    raw = None
    if kf:
        try:
            raw = pathlib.Path(kf).expanduser().read_text().strip()
        except OSError as e:
            raise BIQError(f"cannot read BIQ_PRIVATE_KEY_FILE ({e.strerror})")
    else:
        raw = os.environ.get("BIQ_PRIVATE_KEY", "").strip()
    if not raw:
        raise BIQError("no wallet: set BIQ_PRIVATE_KEY_FILE (a chmod 600 file holding a 0x private key) "
                       "or BIQ_PRIVATE_KEY, for a small wallet that holds USDC on Base")
    try:
        return Account.from_key(raw)
    except Exception:
        raise BIQError("the wallet key is not a valid 32-byte hex private key") from None


def http(url, headers=None, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BIQError(f"network error reaching {urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}")


def build_url(path, params=None):
    q = {k: v for k, v in (params or {}).items() if v is not None}
    return API + path + ("?" + urllib.parse.urlencode(q) if q else "")


def same_resource(a, b):
    """True if two URLs name the same resource (query order and percent-encoding ignored)."""
    pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    return ((pa.scheme, pa.netloc.lower(), pa.path.rstrip("/")) == (pb.scheme, pb.netloc.lower(), pb.path.rstrip("/"))
            and sorted(urllib.parse.parse_qsl(pa.query)) == sorted(urllib.parse.parse_qsl(pb.query)))


def decode_header(value):
    try:
        return json.loads(base64.b64decode(value, validate=True))
    except (ValueError, TypeError):
        return None


def error_text(body):
    try:
        d = json.loads(body)
        return str(d.get("error") or d.get("message") or d)[:300]
    except ValueError:
        return body[:300].decode("utf-8", "replace")


def check_quote(quote, url, max_atomic):
    """Validates an unpaid 402 quote; returns the one Base USDC option it may pay. Raises BIQError otherwise."""
    if not isinstance(quote, dict) or quote.get("x402Version") != 2:
        raise BIQError("refused: the 402 quote is not x402 version 2")
    res = quote.get("resource") or {}
    if not isinstance(res, dict) or not same_resource(str(res.get("url", "")), url):
        raise BIQError("refused: the 402 quote is for a different resource than the one requested")
    base = [a for a in quote.get("accepts") or [] if isinstance(a, dict) and a.get("network") == NETWORK]
    if len(base) != 1:
        raise BIQError("refused: the quote has no single USDC-on-Base option")
    a = base[0]
    if a.get("scheme") != "exact":
        raise BIQError(f"refused: scheme {a.get('scheme')!r} is not 'exact'")
    if str(a.get("asset", "")).lower() != USDC.lower():
        raise BIQError(f"refused: asset {a.get('asset')} is not Circle USDC on Base")
    if str(a.get("payTo", "")).lower() != PAY_TO.lower():
        raise BIQError(f"refused: payee {a.get('payTo')} is not Blockchain IQ's pinned payee {PAY_TO}")
    amt = a.get("amount")
    if not isinstance(amt, str) or not amt.isdigit() or int(amt) <= 0:
        raise BIQError("refused: the quoted amount is not a positive integer")
    if int(amt) > max_atomic:
        raise BIQError(f"refused: price {usd(int(amt))} is above your cap of {usd(max_atomic)} per call "
                       "(raise BIQ_MAX_USD_PER_CALL to allow it)")
    extra = a.get("extra") or {}
    if extra.get("name") != "USD Coin" or extra.get("version") != "2":
        raise BIQError("refused: the quote's EIP-712 domain is not USDC's ('USD Coin', version 2)")
    t = a.get("maxTimeoutSeconds")
    if not isinstance(t, int) or isinstance(t, bool) or not 1 <= t <= 600:
        raise BIQError("refused: the quote's maxTimeoutSeconds is out of range")
    return a


def sign(account, accept, resource, now=None):
    """Signs an EIP-3009 transferWithAuthorization for the quote; returns the x402 v2 payment payload."""
    now = int(now if now is not None else time.time())
    auth = {"from": account.address, "to": accept["payTo"], "value": str(accept["amount"]),
            "validAfter": str(now - 600), "validBefore": str(now + accept["maxTimeoutSeconds"]),
            "nonce": "0x" + secrets.token_hex(32)}
    typed = {
        "types": {
            "EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                             {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}],
            "TransferWithAuthorization": [
                {"name": "from", "type": "address"}, {"name": "to", "type": "address"},
                {"name": "value", "type": "uint256"}, {"name": "validAfter", "type": "uint256"},
                {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}]},
        "primaryType": "TransferWithAuthorization",
        "domain": {"name": accept["extra"]["name"], "version": accept["extra"]["version"],
                   "chainId": CHAIN_ID, "verifyingContract": accept["asset"]},
        "message": {k: (int(v) if k in ("value", "validAfter", "validBefore") else v) for k, v in auth.items()},
    }
    sig = account.sign_typed_data(full_message=typed).signature.hex()
    return {"x402Version": 2, "resource": resource, "accepted": accept,
            "payload": {"signature": sig if sig.startswith("0x") else "0x" + sig, "authorization": auth}}


def usdc_balance(address):
    """USDC on Base held by `address` (atomic), or None if the public RPC is unreachable."""
    data = "0x70a08231" + address[2:].lower().rjust(64, "0")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [{"to": USDC, "data": data}, "latest"]})
    req = urllib.request.Request(os.environ.get("BIQ_BASE_RPC", BASE_RPC), data=body.encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return int(json.load(r)["result"], 16)
    except Exception:
        return None


def get(path, params=None, quote_only=False, quiet=False):
    """GET one Blockchain IQ resource, paying for it if it is paid.

    Returns (json_body, receipt). receipt is None for a free resource; for a paid one it is
    {utc, url, atomic, usd, tx, network, payer, explorer}. With quote_only=True, returns
    (None, {"url", "atomic", "usd"}) after the free 402 and never signs.
    """
    url = build_url(path, params)
    st, hd, body = http(url)
    if st == 200:
        return json.loads(body), None
    if st != 402:
        raise BIQError(f"HTTP {st} from {path}: {error_text(body)} (not charged)", status=st)
    quote = decode_header(hd.get("payment-required", "")) or (json.loads(body) if body[:1] == b"{" else None)
    per_call, daily = caps()
    accept = check_quote(quote, url, per_call)
    amount = int(accept["amount"])
    if quote_only:
        return None, {"url": url, "atomic": amount, "usd": usd(amount)}
    today = spent_today()
    if today + amount > daily:
        raise BIQError(f"refused: {usd(today)} already spent today; {usd(amount)} more would pass your daily cap "
                       f"of {usd(daily)} (BIQ_MAX_USD_PER_DAY)")
    account = load_key()
    bal = usdc_balance(account.address)
    if bal is not None and bal < amount:
        raise BIQError(f"wallet {account.address} holds {usd(bal)} USDC on Base; this call costs {usd(amount)}. "
                       "Fund it with USDC on Base (no ETH needed: the payment is gasless)")
    payment = sign(account, accept, quote["resource"])
    header = base64.b64encode(json.dumps(payment).encode()).decode()
    st, hd, body = http(url, {"PAYMENT-SIGNATURE": header})
    settled = decode_header(hd.get("payment-response", "") or hd.get("x-payment-response", "")) or {}
    if st != 200:
        detail = (decode_header(hd.get("payment-required", "")) or {}).get("error") or error_text(body)
        charged = bool(settled.get("success") and settled.get("transaction"))
        if charged:
            log_receipt({"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "url": url,
                         "atomic": amount, "usd": usd(amount), "tx": settled["transaction"], "error": st})
        raise BIQError(f"HTTP {st} after payment: {detail} ({'charged, tx ' + settled['transaction'] if charged else 'not charged'})",
                       charged=charged, status=st)
    tx = settled.get("transaction")
    receipt = {"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "url": url,
               "atomic": amount, "usd": usd(amount), "tx": tx, "network": settled.get("network", NETWORK),
               "payer": settled.get("payer", account.address),
               "explorer": f"https://basescan.org/tx/{tx}" if tx else None}
    log_receipt(receipt)
    if not quiet:
        print(f"[x402] paid {receipt['usd']} USDC on Base for {path}"
              + (f" | tx {tx} | {receipt['explorer']}" if tx else " | no tx hash returned"), file=sys.stderr)
    return json.loads(body), receipt


def run(main):
    """Runs a skill's main(); prints BIQError as one line and exits 2 (1 if a payment settled)."""
    try:
        sys.exit(main() or 0)
    except BIQError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1 if e.charged else 2)
    except KeyboardInterrupt:
        sys.exit(130)
