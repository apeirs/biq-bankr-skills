# biq-bankr-skills

Three Bankr skills that pay for [Blockchain IQ](https://www.blockchainiq.co) data over
[x402](https://x402.org), in USDC on Base, with no account and no API key. Together they answer the
three questions an onchain agent should ask before it spends money:

| Skill | Question it answers | Paid resource | Price |
|---|---|---|---|
| [`biq-market-brief`](biq-market-brief/SKILL.md) | What is the market doing right now? | `/brief` | $0.01 |
| [`biq-trade-gate`](biq-trade-gate/SKILL.md) | Is a CPI, jobs, FOMC or similar release about to hit? GO or WAIT | `/event-risk` | $0.05 |
| [`biq-x402-preflight`](biq-x402-preflight/SKILL.md) | Is this x402 endpoint I am about to pay a conforming seller? PASS, CAUTION or AVOID | `/x402-seller-history` | $0.05 |

Each folder is a standard skill (`SKILL.md` with `name`/`description` frontmatter plus `scripts/`), so it
installs on its own into Bankr, OpenClaw or Claude Code. All three share one small, pinned x402 payer.

## Quickstart (about 5 minutes, $0.01)

Needs Python 3.10+ and git. You need a wallet holding at least $0.01 of USDC on Base; it needs no ETH,
because x402 payments are gasless EIP-3009 authorizations. Use a small, dedicated wallet.

```bash
git clone https://github.com/apeirs/biq-bankr-skills
cd biq-bankr-skills
python3 -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python -m unittest discover -s tests                  # 37 offline tests, no network, nothing paid

python biq-market-brief/scripts/brief.py --quote      # free: shows the live price, signs nothing

read -rs BIQ_PRIVATE_KEY && export BIQ_PRIVATE_KEY    # paste your wallet's 0x private key (hidden, not in history)
python biq-market-brief/scripts/brief.py              # the paid call: $0.01 USDC on Base
```

The paid call prints its settlement transaction to stderr, then the brief:

```
[x402] paid $0.01 USDC on Base for /brief | tx 0x3fc54a98c6f2cd73d14159c079f6e0ec5b29b335de0f5468b3bc77c52666189e | https://basescan.org/tx/0x3fc54a98c6f2cd73d14159c079f6e0ec5b29b335de0f5468b3bc77c52666189e
Blockchain IQ market brief, as of 2026-12-01T09:51:56.789Z

coin     price (USD)     24h      7d     30d  rank
BTC        61,115.22  +2.52%  +1.94% -21.75%     1
ETH         1,706.95  +2.94%  +1.57% -24.80%     2
SOL            73.54  +2.87%  +5.63% -21.45%     6
XRP           0.9588  +2.02%  +3.82% -22.60%     -

Scheduled in the next 48h (2):
  2026-12-01 --:-- ET  !!  MSCI index removal of Strategy and Metaplanet takes effect [Crypto]
  2026-12-01 10:00 ET  !!  US job openings (JOLTS) [Macro]

Risk flags:
  none

Market data and analysis, not investment advice.
```

Prefer a key file to an environment variable for anything long-lived:
`export BIQ_PRIVATE_KEY_FILE=~/.config/biq/key` (a `chmod 600` file holding the 0x key). The file wins
if both are set.

## The other two skills

```bash
python biq-trade-gate/scripts/gate.py --hours 6        # $0.05
# GO: no importance>=3 event from 1 h ago to 6 h ahead.

python biq-x402-preflight/scripts/preflight.py https://www.blockchainiq.co/api/x402/v1/brief   # $0.05
# Quote from https://www.blockchainiq.co/api/x402/v1/brief (x402 v2):
#   exact eip155:8453 $0.01 [USDC (Base)] -> 0x617dA9383fbA67e86137BC4924b8b7E400fB7C9e
#   exact solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp $0.01 [USDC (Solana)] -> 473o2o4QaubXvvAFr9jikTCEirA6xhpzMSBxJpbTocLf
#   exact eip155:137 $0.01 [USDC (Polygon)] -> 0x617dA9383fbA67e86137BC4924b8b7E400fB7C9e
# Payee 0x617dA9383fbA67e86137BC4924b8b7E400fB7C9e on eip155:8453
# PASS: grade A, score 100, rank 6, 7-day uptime 94%, 30 day(s) of history
#   note: grade changes in the last 7 days: A->B on 2026-11-27, B->A on 2026-11-28, A->B on 2026-11-29, B->A on 2026-11-30
```

Every script takes `--quote` (free, nothing signed) and `--json` (machine-readable output with the
payment receipt). Exit codes are made for automations:

| Script | 0 | 10 / 11 / 12 | 2 | 1 |
|---|---|---|---|---|
| `brief.py` | ok | | error, nothing paid | error after a payment settled |
| `gate.py` | GO | 10 WAIT | error, nothing paid | error after a payment settled |
| `preflight.py` | PASS | 11 CAUTION, 12 AVOID | error, nothing paid | error after a payment settled |

So a Bankr automation can refuse to trade into a CPI print:

```bash
python biq-trade-gate/scripts/gate.py --hours 6 && bankr agent "buy \$20 of ETH on Base"
```

## Install into an agent

Bankr / OpenClaw (one skill at a time, each folder is self-contained):

```
> install the biq-trade-gate skill from https://github.com/apeirs/biq-bankr-skills/tree/main/biq-trade-gate
```

Claude Code: copy or symlink a skill folder into `~/.claude/skills/`. The agent reads `SKILL.md` and runs
the script; the wallet comes from `BIQ_PRIVATE_KEY_FILE` in the agent's environment.

Already have a Bankr wallet and the `bankr` CLI? Bankr can pay the same resources itself, for example
`bankr x402 call https://www.blockchainiq.co/api/x402/v1/brief --max-payment 0.01`. The scripts here
add the parts a raw call lacks: payee pinning, spend caps, verdicts and exit codes. (The Bankr CLI path
is documented by Bankr and is not covered by this repo's tests.)

## How payment works, and what it refuses

`shared/biq_x402.py` (copied into each `scripts/` folder; a test keeps the copies identical):

1. GET the resource unpaid. Blockchain IQ answers `402` with a base64 `PAYMENT-REQUIRED` quote.
   Any other status (404 unknown wallet, 503 stale data) is reported and nothing is signed.
2. The quote must pass every pin, or the script stops before signing:
   x402 version 2; the quote's resource is the exact URL requested; scheme `exact` on Base mainnet
   (`eip155:8453`); asset Circle USDC `0x8335…2913` with its EIP-712 domain (`USD Coin`, version 2);
   payee Blockchain IQ's `0x617dA9383fbA67e86137BC4924b8b7E400fB7C9e`; price at or under
   `BIQ_MAX_USD_PER_CALL` (default `0.05`, hard ceiling `1.00`); today's spend plus this price at or under
   `BIQ_MAX_USD_PER_DAY` (default `1.00`).
3. It checks the wallet's USDC balance on Base and stops with a clear message if it is too low.
4. It signs one `transferWithAuthorization` for exactly the quoted amount (random 32-byte nonce, valid
   for the quote's timeout) and retries once with `PAYMENT-SIGNATURE`. It never retries a payment.
5. On `200` it decodes `PAYMENT-RESPONSE`, prints the tx hash and Basescan link, and appends a receipt to
   `~/.biq-x402/receipts.jsonl` (`BIQ_LEDGER` to move it), which the daily cap reads.
   On a rejected payment it reports the server's reason and whether anything was charged.

The key is read only from `BIQ_PRIVATE_KEY_FILE` or `BIQ_PRIVATE_KEY`, used only to sign locally, and
never printed, logged or sent; error messages never include it. The repository holds no secrets, and a
test scans it for key-shaped assignments.

| Variable | Default | Meaning |
|---|---|---|
| `BIQ_PRIVATE_KEY_FILE` / `BIQ_PRIVATE_KEY` | none | wallet that pays (file wins) |
| `BIQ_MAX_USD_PER_CALL` | `0.05` | largest price one call may pay |
| `BIQ_MAX_USD_PER_DAY` | `1.00` | daily ceiling across all three skills (UTC day) |
| `BIQ_LEDGER` | `~/.biq-x402/receipts.jsonl` | receipt log |
| `BIQ_BASE_RPC` | `https://mainnet.base.org` | RPC used only for the balance check |

## Tests

`python -m unittest discover -s tests` runs offline against a fake server and the example responses
from the Blockchain IQ catalog. Covered: every payment pin (payee, asset, network, scheme, EIP-712 domain,
version, resource URL, per-call cap), the signature recovers to the payer under USDC's EIP-712 domain,
unique nonces, exactly one signed retry, a rejected payment reported as not charged, non-402 errors sign
nothing, quote mode never signs, the daily cap, the low-balance stop, key-free error messages, key-file
precedence, the gate's US Eastern time handling (EDT and EST), windows and importance filter, untimed
events, the preflight verdict rules, v1 and v2 quote parsing, the library copies and the skill frontmatter.

## Proof of a paid call

[`0x3fc54a98…6189e`](https://basescan.org/tx/0x3fc54a98c6f2cd73d14159c079f6e0ec5b29b335de0f5468b3bc77c52666189e):
0.01 USDC on Base from the author's wallet to Blockchain IQ for `/brief`, made by `brief.py` on 2026-12-01.
The same calls were then repeated from a fresh clone following this README: `/brief`
[`0xebe0bce7…ffd59`](https://basescan.org/tx/0xebe0bce7b17c632855dcdfe9c294ea31575c8ff9d2c61501de467d8d335ffd59),
`/event-risk` [`0x295d7bcf…15fc1`](https://basescan.org/tx/0x295d7bcf2713561807d58fa6e1d489866cc1f854556f48585906a76766915fc1),
`/x402-seller-history` [`0xc7075bb3…91cb0`](https://basescan.org/tx/0xc7075bb3fec712085cb64ad68b68a77a114bebfbf65395a9f64163f0fe891cb0).

## Credits and licence

Built by apeir, with AI assistance, for the Blockchain IQ Happy Holidays Build Contest (Bankr skills slot).
Data from Blockchain IQ ([terms](https://www.blockchainiq.co/terms)); x402 index data attributed by
Blockchain IQ to x402-list.com (CC BY 4.0) and Coinbase CDP Bazaar. Market data and analysis, not
investment advice. Code under the [MIT licence](LICENSE).
