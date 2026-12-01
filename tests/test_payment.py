"""Offline tests for the pinned x402 payer (no network, no real wallet, nothing paid)."""
import base64
import copy
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
import biq_x402 as x  # noqa: E402
from eth_account import Account  # noqa: E402
from eth_account.messages import encode_typed_data  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
QUOTE = json.loads((FIX / "quote_brief.json").read_text())
BRIEF = json.loads((FIX / "brief.json").read_text())
URL = x.API + "/brief"
TEST_KEY = "0x" + "11" * 32  # throwaway test key, holds nothing


def b64(obj):
    return base64.b64encode(json.dumps(obj).encode()).decode()


class QuoteChecks(unittest.TestCase):
    def test_real_quote_passes_and_picks_base(self):
        a = x.check_quote(QUOTE, URL, 50_000)
        self.assertEqual(a["network"], "eip155:8453")
        self.assertEqual(a["amount"], "10000")

    def refuse(self, mutate, cap=50_000, url=URL, msg=None):
        q = copy.deepcopy(QUOTE)
        mutate(q)
        with self.assertRaises(x.BIQError) as cm:
            x.check_quote(q, url, cap)
        if msg:
            self.assertIn(msg, str(cm.exception))

    def base(self, q):
        return next(a for a in q["accepts"] if a["network"] == "eip155:8453")

    def test_wrong_payee(self):
        self.refuse(lambda q: self.base(q).update(payTo="0x" + "ab" * 20), msg="payee")

    def test_wrong_asset(self):
        self.refuse(lambda q: self.base(q).update(asset="0x" + "cd" * 20), msg="asset")

    def test_price_over_cap(self):
        self.refuse(lambda q: None, cap=9_999, msg="above your cap")

    def test_v1_refused(self):
        self.refuse(lambda q: q.update(x402Version=1), msg="version 2")

    def test_other_resource_refused(self):
        self.refuse(lambda q: q["resource"].update(url=x.API + "/networks"), msg="different resource")

    def test_no_base_option(self):
        self.refuse(lambda q: q.update(accepts=[a for a in q["accepts"] if a["network"] != "eip155:8453"]))

    def test_scheme_and_domain(self):
        self.refuse(lambda q: self.base(q).update(scheme="upto"), msg="scheme")
        self.refuse(lambda q: self.base(q).update(extra={"name": "Fake", "version": "2"}), msg="EIP-712 domain")

    def test_resource_url_normalisation(self):
        self.assertTrue(x.same_resource(x.API + "/x?payTo=0xA&network=eip155%3A8453",
                                        x.API + "/x?network=eip155:8453&payTo=0xA"))
        self.assertFalse(x.same_resource(x.API + "/x?days=1", x.API + "/x?days=2"))


class Signing(unittest.TestCase):
    def test_signature_recovers_to_payer(self):
        acct = Account.from_key(TEST_KEY)
        accept = x.check_quote(QUOTE, URL, 50_000)
        p = x.sign(acct, accept, QUOTE["resource"], now=1_800_000_000)
        auth = p["payload"]["authorization"]
        self.assertEqual(p["x402Version"], 2)
        self.assertEqual(auth["to"], x.PAY_TO)
        self.assertEqual(auth["value"], "10000")
        self.assertEqual(int(auth["validBefore"]) - 1_800_000_000, accept["maxTimeoutSeconds"])
        typed = {"types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                            {"name": "chainId", "type": "uint256"},
                                            {"name": "verifyingContract", "type": "address"}],
                           "TransferWithAuthorization": [{"name": n, "type": t} for n, t in (
                               ("from", "address"), ("to", "address"), ("value", "uint256"), ("validAfter", "uint256"),
                               ("validBefore", "uint256"), ("nonce", "bytes32"))]},
                 "primaryType": "TransferWithAuthorization",
                 "domain": {"name": "USD Coin", "version": "2", "chainId": 8453, "verifyingContract": x.USDC},
                 "message": {**auth, "value": int(auth["value"]), "validAfter": int(auth["validAfter"]),
                             "validBefore": int(auth["validBefore"])}}
        signer = Account.recover_message(encode_typed_data(full_message=typed), signature=p["payload"]["signature"])
        self.assertEqual(signer, acct.address)

    def test_nonces_are_unique(self):
        acct = Account.from_key(TEST_KEY)
        accept = x.check_quote(QUOTE, URL, 50_000)
        n = {x.sign(acct, accept, QUOTE["resource"])["payload"]["authorization"]["nonce"] for _ in range(20)}
        self.assertEqual(len(n), 20)


class FakeServer:
    """Stands in for x.http: 402 first, then whatever `paid` returns for the signed retry."""

    def __init__(self, paid):
        self.paid, self.calls = paid, []

    def __call__(self, url, headers=None, timeout=60):
        self.calls.append((url, headers or {}))
        if "PAYMENT-SIGNATURE" not in (headers or {}):
            return 402, {"payment-required": b64(QUOTE)}, b'{"error":"Payment required"}'
        return self.paid(json.loads(base64.b64decode(headers["PAYMENT-SIGNATURE"])))


class GetFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"BIQ_PRIVATE_KEY": TEST_KEY,
                                                "BIQ_LEDGER": str(pathlib.Path(self.tmp.name) / "r.jsonl")})
        self.env.start()
        mock.patch.object(x, "usdc_balance", return_value=5_000_000).start()

    def tearDown(self):
        mock.patch.stopall()
        self.env.stop()
        self.tmp.cleanup()

    def test_paid_call_returns_body_and_receipt(self):
        tx = "0x" + "ab" * 32
        srv = FakeServer(lambda p: (200, {"payment-response": b64({"success": True, "transaction": tx,
                                                                   "network": "eip155:8453",
                                                                   "payer": p["payload"]["authorization"]["from"]})},
                                    json.dumps(BRIEF).encode()))
        with mock.patch.object(x, "http", srv), redirect_stderr(io.StringIO()) as err:
            body, r = x.get("/brief")
        self.assertEqual(body["data"]["coins"][0]["symbol"], "btc")
        self.assertEqual((r["tx"], r["atomic"], r["usd"]), (tx, 10_000, "$0.01"))
        self.assertEqual(r["explorer"], f"https://basescan.org/tx/{tx}")
        self.assertEqual(len(srv.calls), 2)  # one quote, exactly one signed retry
        self.assertEqual(x.spent_today(), 10_000)
        self.assertNotIn(TEST_KEY[2:], err.getvalue())

    def test_rejected_payment_is_reported_not_charged(self):
        srv = FakeServer(lambda p: (402, {"payment-required": b64({**QUOTE, "error": "insufficient_funds"})}, b"{}"))
        with mock.patch.object(x, "http", srv), self.assertRaises(x.BIQError) as cm:
            x.get("/brief", quiet=True)
        self.assertIn("insufficient_funds", str(cm.exception))
        self.assertIn("not charged", str(cm.exception))
        self.assertFalse(cm.exception.charged)
        self.assertEqual(len(srv.calls), 2)  # never retries a payment

    def test_non_402_error_signs_nothing(self):
        calls = []

        def srv(url, headers=None, timeout=60):
            calls.append(headers)
            return 503, {}, b'{"error":"stale data"}'
        with mock.patch.object(x, "http", srv), self.assertRaises(x.BIQError) as cm:
            x.get("/brief")
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(calls, [None])

    def test_quote_only_never_signs(self):
        srv = FakeServer(lambda p: self.fail("signed in quote mode"))
        with mock.patch.object(x, "http", srv), mock.patch.dict(os.environ, {"BIQ_PRIVATE_KEY": ""}):
            body, q = x.get("/brief", quote_only=True)
        self.assertIsNone(body)
        self.assertEqual(q["usd"], "$0.01")

    def test_daily_cap(self):
        x.log_receipt({"utc": x.dt.datetime.now(x.dt.timezone.utc).isoformat(), "atomic": 995_000})
        srv = FakeServer(lambda p: self.fail("paid past the daily cap"))
        with mock.patch.object(x, "http", srv), self.assertRaises(x.BIQError) as cm:
            x.get("/brief")
        self.assertIn("daily cap", str(cm.exception))

    def test_low_balance_refused_before_signing(self):
        srv = FakeServer(lambda p: self.fail("signed with an empty wallet"))
        with mock.patch.object(x, "http", srv), mock.patch.object(x, "usdc_balance", return_value=0), \
                self.assertRaises(x.BIQError) as cm:
            x.get("/brief")
        self.assertIn("holds $0.00 USDC", str(cm.exception))

    def test_missing_and_bad_key_messages_hide_key(self):
        with mock.patch.dict(os.environ, {"BIQ_PRIVATE_KEY": ""}), self.assertRaises(x.BIQError) as cm:
            x.load_key()
        self.assertIn("BIQ_PRIVATE_KEY_FILE", str(cm.exception))
        bad = "0x" + "zz" * 32
        with mock.patch.dict(os.environ, {"BIQ_PRIVATE_KEY": bad}), self.assertRaises(x.BIQError) as cm:
            x.load_key()
        self.assertNotIn("zz" * 8, str(cm.exception))

    def test_key_file_wins(self):
        kf = pathlib.Path(self.tmp.name) / "k"
        kf.write_text(TEST_KEY + "\n")
        with mock.patch.dict(os.environ, {"BIQ_PRIVATE_KEY_FILE": str(kf), "BIQ_PRIVATE_KEY": "junk"}):
            self.assertEqual(x.load_key().address, Account.from_key(TEST_KEY).address)


if __name__ == "__main__":
    unittest.main()
