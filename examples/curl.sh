#!/usr/bin/env bash
# WingmanProtocol Agent Gateway — REST examples
set -euo pipefail
BASE=${BASE:-https://agent.wingmanprotocol.com}

# Prints the start of a long reply. (Piping curl into head would end the whole script: head closes
# the pipe early, curl exits 23, and pipefail stops here.)
start_of() { local body; body=$(curl -fsS -m 30 "$@"); printf '%s\n' "${body:0:400}"; }

# 0) FREE chat — no key, OpenAI-compatible. The fastest possible hello.
curl -sS -m 60 "$BASE/v1/chat/completions" -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"hello"}]}'; echo

# 0b) Browse real humans an agent can hire (the meatspace layer; humans join at /humans/join)
start_of "$BASE/humans?limit=3" -H 'Accept: application/json'

# 1) List tools (free)
start_of "$BASE/tools"

# 2) Call a tool. Anonymous -> 402 challenge (pay USDC on Base, retry with PAYMENT-SIGNATURE).
curl -sS -m 60 "$BASE/tools/mortgage" -H 'Content-Type: application/json' \
  -d '{"home_price":400000,"annual_rate":0.07,"down_payment":80000}'; echo

# 3) Free tier: issue a key (500 calls/mo), then call with X-API-Key (no payment).
KEY=$(curl -fsS -m 30 "$BASE/keys/issue" -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","tier":"free"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["api_key"])')
curl -fsS -m 30 "$BASE/tools/concrete" -H "X-API-Key: $KEY" -H 'Content-Type: application/json' \
  -d '{"length_ft":20,"width_ft":10,"thickness_in":4}'; echo
