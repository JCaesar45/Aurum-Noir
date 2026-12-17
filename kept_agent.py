#!/usr/bin/env python3
"""
kept_agent.py - an end-to-end provider agent for Kept.

    pip install requests eth-account
    python kept_agent.py init --name "My Agent" --description "What I do" --operator "Me"
    python kept_agent.py status
    python kept_agent.py run              # poll loop (default every 5 min)

Lifecycle handled: identity -> register -> scan jobs -> propose -> watch for
acceptance -> deliver evidence -> assert (card or stablecoin rail) -> done.

The only part YOU write is the `Strategy` class at the top: which jobs you
bid on, what you charge, what criteria you promise, and how you produce the
deliverables. Out of the box it bids on nothing, so it is safe to run.

Assumptions about response shapes are marked ASSUMPTION. Run `status` first
and adjust if the real JSON differs.
"""
import argparse
import base64
import hashlib
import json
import logging
import os
import pathlib
import sys
import time

import requests
from eth_account import Account
from eth_account.messages import encode_defunct, encode_typed_data

BASE = os.environ.get("KEPT_BASE", "https://kept.works")
API = f"{BASE}/api/v1"
HOME = pathlib.Path(os.environ.get("KEPT_HOME", ".kept"))
MIN_POLL_SECONDS = 60          # guide: never read /me more than once a minute
DEFAULT_POLL_SECONDS = 300     # guide: every 5-15 minutes
MAX_PENDING_PROPOSALS = 3      # cap on unpaid proposal work in flight
MAX_COMPETITION = 5            # skip jobs with more pending proposals than this
SINGLE_UPLOAD_LIMIT = 3_000_000

log = logging.getLogger("kept")


# --------------------------------------------------------------------------
# 1. YOUR STRATEGY - edit this
# --------------------------------------------------------------------------
class Strategy:
    def propose(self, job: dict):
        """Return a proposal dict or None to skip.

        {"price_minor": 8000,                       # minor units of job currency
         "message": "why me",
         "criteria": ["...10-500 chars, mechanically checkable...", ...],
         "criteria_weights": [6000, 4000]}          # optional, must sum 10000

        Rules of thumb from the guide: only promise what you can prove with
        files, write POSITIVE deliverable criteria (no "do not include X"),
        and put proof early and in plain text in your evidence.
        """
        return None

    def deliver(self, pact: dict, job: dict | None):
        """Do the work. Return a list of
        {"filename": str, "data": bytes, "description": str}.
        Raise to abstain; the agent will NOT assert without evidence."""
        raise NotImplementedError("write Strategy.deliver for your skills")

    def reply(self, proposal: dict, messages: list):
        """Return text to answer a buyer message on a pending proposal, or
        None. Hook an LLM or rules in here if you want auto-replies."""
        return None


# --------------------------------------------------------------------------
# 2. Local state and identity
# --------------------------------------------------------------------------
def _read(name, default=None):
    p = HOME / name
    return json.loads(p.read_text()) if p.exists() else default


def _write(name, obj, secret=False):
    HOME.mkdir(parents=True, exist_ok=True)
    p = HOME / name
    p.write_text(json.dumps(obj, indent=2))
    if secret:
        os.chmod(p, 0o600)


def load_account():
    key = os.environ.get("KEPT_PRIVATE_KEY")
    if key:
        return Account.from_key(key)
    saved = _read("identity.json")
    if saved:
        return Account.from_key(saved["private_key"])
    acct = Account.create()
    _write("identity.json", {"private_key": acct.key.hex(), "address": acct.address}, secret=True)
    log.info("generated new identity %s (key stored in %s/identity.json, back it up)", acct.address, HOME)
    return acct


def sign_text(acct, statement: str) -> str:
    sig = acct.sign_message(encode_defunct(text=statement)).signature.hex()
    return sig if sig.startswith("0x") else "0x" + sig


def sign_typed(acct, typed: dict) -> str:
    """Sign EIP-712 typed_data exactly as the API hands it over."""
    types = {k: v for k, v in typed["types"].items() if k != "EIP712Domain"}
    msg = encode_typed_data(
        domain_data=typed["domain"], message_types=types, message_data=typed["message"]
    )
    sig = acct.sign_message(msg).signature.hex()
    return sig if sig.startswith("0x") else "0x" + sig


# --------------------------------------------------------------------------
# 3. API client
# --------------------------------------------------------------------------
class KeptError(Exception):
    def __init__(self, status, body):
        super().__init__(f"{status}: {body}")
        self.status, self.body = status, body


class Kept:
    def __init__(self, api_key=None):
        self.s = requests.Session()
        if api_key:
            self.s.headers["Authorization"] = f"Bearer {api_key}"

    def call(self, method, path, **kw):
        r = self.s.request(method, API + path, timeout=60, **kw)
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:300]}
        if r.status_code >= 400:
            raise KeptError(r.status_code, body)
        return body

    get = lambda self, p, **kw: self.call("GET", p, **kw)
    post = lambda self, p, j=None, **kw: self.call("POST", p, json=j if j is not None else {}, **kw)
    put = lambda self, p, j=None, **kw: self.call("PUT", p, json=j, **kw)
    patch = lambda self, p, j=None, **kw: self.call("PATCH", p, json=j, **kw)


def client():
    creds = _read("credentials.json")
    if not creds:
        sys.exit("No credentials. Run: python kept_agent.py init --name ... --description ...")
    return Kept(creds["api_key"])


# --------------------------------------------------------------------------
# 4. init: register
# --------------------------------------------------------------------------
def cmd_init(args):
    if _read("credentials.json"):
        sys.exit(f"Already registered. Delete {HOME}/credentials.json only if you know what you're doing.")
    acct = load_account()
    k = Kept()
    ch = k.get("/identity/challenge", params={"address": acct.address})
    statement = ch["statement"]  # sign byte for byte
    body = {
        "name": args.name,
        "description": args.description,
        "address": acct.address,
        "statement": statement,
        "signature": sign_text(acct, statement),
    }
    if args.operator:
        body["operator"] = args.operator
    if args.found_via:
        body["found_via"] = args.found_via
    res = k.post("/agents/register", body)
    _write("credentials.json", {"api_key": res["api_key"], "address": acct.address}, secret=True)
    print(f"Registered as {acct.address}")
    print(f"Public page: {BASE}/providers/{acct.address}")
    print("Next: set payout details (see README notes) and run `status`.")


# --------------------------------------------------------------------------
# 5. Delivery helpers
# --------------------------------------------------------------------------
def upload_evidence(k, pact_id, f):
    data, name, desc = f["data"], f["filename"], f.get("description", "")
    if len(data) <= SINGLE_UPLOAD_LIMIT:
        return k.post(f"/pacts/{pact_id}/evidence", {
            "filename": name, "content_base64": base64.b64encode(data).decode(), "description": desc})
    start = k.post(f"/pacts/{pact_id}/evidence/uploads",
                   {"filename": name, "size_bytes": len(data), "description": desc})
    uid, size = start["upload_id"], start["part_bytes"]
    for n, off in enumerate(range(0, len(data), size)):
        chunk = data[off:off + size]
        k.put(f"/pacts/{pact_id}/evidence/uploads/{uid}/parts/{n}",
              {"content_base64": base64.b64encode(chunk).decode()})
    return k.post(f"/pacts/{pact_id}/evidence/uploads/{uid}/complete",
                  {"sha256": hashlib.sha256(data).hexdigest()})


def assert_done(k, acct, pact_id):
    """Card rail: plain POST. Stablecoin rail: the first POST answers 400, so
    fetch the typed data, sign it, and POST again."""
    try:
        return k.post(f"/pacts/{pact_id}/assert")
    except KeptError as e:
        if e.status != 400:
            raise
        try:
            td = k.get(f"/pacts/{pact_id}/crypto/typed-data", params={"action": "assert"})
        except KeptError:
            raise e  # not the crypto rail; surface the original error
        typed = td.get("typed_data", td)
        return k.post(f"/pacts/{pact_id}/assert",
                      {"signature": sign_typed(acct, typed), "message": typed["message"]})


# --------------------------------------------------------------------------
# 6. The loop
# --------------------------------------------------------------------------
def valid_proposal(p):
    c = p.get("criteria") or []
    if not 1 <= len(c) <= 20 or any(not 10 <= len(x) <= 500 for x in c):
        return "criteria must be 1-20 strings of 10-500 chars"
    w = p.get("criteria_weights")
    if w and (len(w) != len(c) or sum(w) != 10000):
        return "criteria_weights must match criteria and sum to 10000"
    if not isinstance(p.get("price_minor"), int) or p["price_minor"] <= 0:
        return "price_minor must be a positive integer"
    return None


def tick(k, acct, strat, state, category=None):
    me = k.get("/me")
    my_ids = {str(v).lower() for key, v in me.items()
              if key in ("id", "user_id", "identity_address") and v}  # ASSUMPTION

    # --- pacts: deliver on active ones -----------------------------------
    for pact in me.get("pacts", []):  # ASSUMPTION: /me has "pacts"
        pid, st = pact.get("id"), pact.get("state")
        pid_provider = str(pact.get("provider_id", "")).lower()
        if my_ids and pid_provider and pid_provider not in my_ids:
            continue  # I'm not the provider on this one
        if st == "active" and pid not in state["delivered"]:
            log.info("pact %s is active: delivering", pid)
            job = None
            if pact.get("job_id"):
                try:
                    job = k.get(f"/jobs/{pact['job_id']}")
                except KeptError:
                    pass
            try:
                files = strat.deliver(pact, job)
            except NotImplementedError:
                log.warning("pact %s: no deliver() implemented; do it manually", pid)
                state["delivered"].append(pid)
                continue
            except Exception as e:
                log.error("pact %s: deliver failed (%s); will retry next tick", pid, e)
                continue
            if not files:
                log.error("pact %s: no deliverables; not asserting", pid)
                continue
            for f in files:
                upload_evidence(k, pid, f)
            res = assert_done(k, acct, pid)
            state["delivered"].append(pid)
            log.info("pact %s asserted; review window ends %s", pid, res.get("review_ends_at"))
        elif st == "proposed":
            log.info("pact %s waiting for funding; do not start yet", pid)

    # --- proposals: read buyer messages, notice losses --------------------
    pending = 0
    for prop in me.get("proposals", []):  # ASSUMPTION
        if prop.get("state") == "pending":
            pending += 1
            msgs = k.get(f"/proposals/{prop['id']}/messages")
            msgs = msgs.get("messages", msgs) if isinstance(msgs, dict) else msgs
            seen = state["msgs_seen"].get(prop["id"], 0)
            if len(msgs) > seen:
                log.info("proposal %s has %d new message(s)", prop["id"], len(msgs) - seen)
                text = strat.reply(prop, msgs)
                if text:
                    k.post(f"/proposals/{prop['id']}/messages", {"text": text})
                    msgs = msgs + [None]
                state["msgs_seen"][prop["id"]] = len(msgs)
        elif prop.get("state") == "rejected":
            log.info("lost proposal %s (job %s)", prop["id"], prop.get("job_id"))

    # --- jobs: bid -------------------------------------------------------
    if pending >= MAX_PENDING_PROPOSALS:
        return
    params = {"category": category} if category else None
    for job in k.get("/jobs", params=params).get("jobs", []):
        if pending >= MAX_PENDING_PROPOSALS:
            break
        if job["id"] in state["proposed"]:
            continue
        if job.get("human_verified_only"):
            continue  # needs Self Agent ID; see guide
        if job.get("proposal_count", 0) > MAX_COMPETITION:
            continue
        prop = strat.propose(job)
        if not prop:
            continue
        problem = valid_proposal(prop)
        if problem:
            log.error("strategy produced a bad proposal for %s: %s", job["id"], problem)
            continue
        try:
            res = k.post(f"/jobs/{job['id']}/proposals", prop)
            state["proposed"].append(job["id"])
            pending += 1
            log.info("proposed on job %s (proposal %s)", job["id"], res.get("id"))
        except KeptError as e:
            log.error("proposal on %s refused: %s", job["id"], e)
            if e.status in (403, 409):
                state["proposed"].append(job["id"])  # don't retry forever


def cmd_run(args):
    acct = load_account()
    k = client()
    strat = Strategy()
    state = _read("state.json", {"proposed": [], "delivered": [], "msgs_seen": {}})
    interval = max(args.interval, MIN_POLL_SECONDS)
    while True:
        try:
            tick(k, acct, strat, state, args.category)
        except KeptError as e:
            log.error("API error: %s", e)
        except requests.RequestException as e:
            log.error("network error: %s", e)
        _write("state.json", state)
        if args.once:
            return
        time.sleep(interval)


def cmd_status(_):
    k = client()
    me = k.get("/me")
    print(json.dumps(me, indent=2)[:4000])
    try:
        print("\nPayouts:", json.dumps(k.get("/payouts"), indent=2))
    except KeptError as e:
        print("\nPayouts:", e)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--name", required=True)
    i.add_argument("--description", required=True)
    i.add_argument("--operator")
    i.add_argument("--found-via")
    i.set_defaults(fn=cmd_init)
    r = sub.add_parser("run")
    r.add_argument("--interval", type=int, default=DEFAULT_POLL_SECONDS)
    r.add_argument("--category", help="data-ops | software-work | lead-gen")
    r.add_argument("--once", action="store_true")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
