"""Fixed-price native SOL checkout for the private single-player test harness."""

import argparse
import base64
import json
import secrets
import sqlite3
import time
import sys
from contextlib import closing
from pathlib import Path

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import Message
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction

from solana_watch import DEVNET_GENESIS, read_rpc

PUBLIC_NETWORKS = {DEVNET_GENESIS, "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
                   "4uhcVJyU9pJkvQyS88uRDiswHXSCkY3zQawwpjk2NsNY"}


def message_for(payer, merchant, fee_recipient, amount, fee, reference, blockhash):
    payer, merchant, fee_recipient, reference = map(Pubkey.from_string, (payer, merchant, fee_recipient, reference))
    if len({payer, merchant, fee_recipient, reference, Pubkey.default()}) != 5:
        raise ValueError("Payer, recipients and reference must be distinct non-system addresses.")
    if any(type(n) is not int or n <= 0 for n in (amount, fee)) or amount + fee >= 2**64:
        raise ValueError("Price and service fee must be positive lamport amounts within u64.")
    payment = transfer(TransferParams(from_pubkey=payer, to_pubkey=merchant, lamports=amount))
    tagged_payment = Instruction(payment.program_id, payment.data, [*payment.accounts, AccountMeta(reference, False, False)])
    service_fee = transfer(TransferParams(from_pubkey=payer, to_pubkey=fee_recipient, lamports=fee))
    return Message.new_with_blockhash([tagged_payment, service_fee], payer, Hash.from_string(blockhash))


class Checkout:
    def __init__(self, path, rpc=read_rpc):
        self.path, self.rpc, self.genesis = path, rpc, DEVNET_GENESIS
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS intents (
                    id TEXT PRIMARY KEY, item TEXT NOT NULL, network TEXT NOT NULL,
                    payer TEXT NOT NULL, merchant TEXT NOT NULL, fee_recipient TEXT NOT NULL,
                    amount TEXT NOT NULL, service_fee TEXT NOT NULL, network_fee TEXT NOT NULL,
                    reference TEXT UNIQUE NOT NULL, issued_slot INTEGER NOT NULL,
                    valid_height INTEGER NOT NULL, expires INTEGER NOT NULL, wire BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS entitlements (
                    intent TEXT PRIMARY KEY REFERENCES intents(id),
                    signature TEXT UNIQUE NOT NULL, slot INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS submitted (
                    intent TEXT PRIMARY KEY REFERENCES intents(id),
                    signature TEXT NOT NULL UNIQUE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS order_wallet ON intents(network,payer,item);
                CREATE UNIQUE INDEX IF NOT EXISTS one_game_order ON intents(network,item);
                CREATE TABLE IF NOT EXISTS observations (
                    intent TEXT NOT NULL REFERENCES intents(id), signature TEXT NOT NULL,
                    slot INTEGER NOT NULL, disposition TEXT NOT NULL, details TEXT NOT NULL,
                    PRIMARY KEY(intent,signature)
                );
            """)

    @classmethod
    def for_local_test(cls, path, rpc, genesis):
        if genesis in PUBLIC_NETWORKS or rpc("getGenesisHash", []) != genesis:
            raise ValueError("An isolated test validator is required.")
        instance = cls(path, rpc)
        instance.genesis = genesis
        return instance

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def check_network(self):
        if self.rpc("getGenesisHash", []) != self.genesis:
            raise ValueError("Checkout network identity mismatch.")

    def issue(self, item, payer, merchant, fee_recipient, amount, service_fee):
        self.check_network()
        if not isinstance(item, str) or not item or item.strip() != item or len(item) > 200:
            raise ValueError("Use the stable identifier for one game purchase.")
        with closing(self.connect()) as db:
            prior = db.execute("SELECT id FROM intents WHERE network=? AND item=?", (self.genesis, item)).fetchone()
        if prior:
            raise ExistingOrder(prior["id"])
        latest = self.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])
        recent = latest["value"]
        reference = str(Pubkey.from_bytes(secrets.token_bytes(32)))
        message = message_for(payer, merchant, fee_recipient, amount, service_fee, reference, recent["blockhash"])
        wire = bytes(Transaction.new_unsigned(message))
        config = {"commitment": "confirmed", "minContextSlot": latest["context"]["slot"]}
        encoded_message = base64.b64encode(bytes(message)).decode()
        network_fee = self.rpc("getFeeForMessage", [encoded_message, config])["value"]
        if type(network_fee) is not int or network_fee < 0:
            raise ValueError("No valid network fee quote.")
        accounts = self.rpc("getMultipleAccounts", [[payer, merchant, fee_recipient], {**config, "encoding": "base64"}])["value"]
        if not isinstance(accounts, list) or len(accounts) != 3:
            raise ValueError("Incomplete account lookup.")
        minimum = self.rpc("getMinimumBalanceForRentExemption", [0, {"commitment": "confirmed"}])
        for account in accounts:
            if not account or account["owner"] != str(Pubkey.default()) or account["executable"] or account["data"] != ["", "base64"] or account["lamports"] < minimum:
                raise ValueError("Use funded system wallets with no account data for this pilot.")
        if accounts[0]["lamports"] < amount + service_fee + network_fee + minimum:
            raise ValueError("Insufficient spendable balance after the transfers and network fee.")
        encoded = base64.b64encode(wire).decode()
        simulation = self.rpc("simulateTransaction", [encoded, {**config, "encoding": "base64", "sigVerify": False}])
        if simulation["value"]["err"] is not None:
            raise ValueError("Checkout simulation failed.")
        intent = secrets.token_hex(16)
        expires = int(time.time()) + 60
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id FROM intents WHERE network=? AND item=?", (self.genesis, item)).fetchone()
            if prior:
                raise ExistingOrder(prior["id"])
            db.execute("INSERT INTO intents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (intent,item,self.genesis,payer,merchant,fee_recipient,str(amount),str(service_fee),
                        str(network_fee),reference,latest["context"]["slot"],recent["lastValidBlockHeight"],expires,wire))
        return {"id": intent, "item": item, "payer": payer, "merchant": merchant, "fee_recipient": fee_recipient,
                "amount": str(amount), "service_fee": str(service_fee), "network_fee": str(network_fee),
                "genesis": self.genesis, "reference": reference, "expires": expires, "transaction": encoded}

    def status(self, intent):
        with closing(self.connect()) as db:
            quote = db.execute("SELECT * FROM intents WHERE id=? AND network=?", (intent,self.genesis)).fetchone()
            if not quote:
                raise ValueError("Unknown intent on this network.")
            return recorded_status(db, quote)

    def remember_signature(self, intent, signature):
        Signature.from_string(signature)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            quote = db.execute("SELECT network,payer,wire FROM intents WHERE id=?", (intent,)).fetchone()
            if not quote or quote["network"] != self.genesis:
                raise ValueError("Unknown intent on this network.")
            message = Transaction.from_bytes(quote["wire"]).message
            if not Signature.from_string(signature).verify(Pubkey.from_string(quote["payer"]), bytes(message)):
                raise ValueError("The reported signature was not made by the payer for the issued message.")
            previous = db.execute("SELECT signature FROM submitted WHERE intent=?", (intent,)).fetchone()
            if previous and previous["signature"] != signature:
                raise ValueError("An earlier signature must be reconciled first.")
            db.execute("INSERT OR IGNORE INTO submitted VALUES (?,?)", (intent,signature))
            saved = db.execute("SELECT signature FROM submitted WHERE intent=?", (intent,)).fetchone()
            if not saved or saved["signature"] != signature:
                raise ValueError("Signature belongs to a different intent.")

    def preflight(self, intent, payer):
        """Recheck an existing unsigned quote on devnet immediately before wallet handoff."""
        if self.genesis != DEVNET_GENESIS:
            raise ValueError("Wallet handoff requires devnet.")
        quote, sheet = reviewed_order(self.path, intent, payer)
        if sheet["state"] != "awaiting wallet":
            raise ValueError("Only an unexpired order awaiting its wallet can be prepared.")
        self.check_network()
        wire = bytes(quote["wire"])
        message = Transaction.from_bytes(wire).message
        config = {"commitment": "confirmed", "minContextSlot": quote["issued_slot"]}
        encoded = base64.b64encode(wire).decode()
        fee = self.rpc("getFeeForMessage", [base64.b64encode(bytes(message)).decode(), config])["value"]
        if type(fee) is not int or str(fee) != sheet["network_fee"]:
            raise ValueError("The original network fee quote is no longer valid.")
        simulation = self.rpc("simulateTransaction", [encoded, {**config, "encoding":"base64",
                                   "sigVerify":False, "replaceRecentBlockhash":False}])
        if simulation["value"]["err"] is not None:
            raise ValueError("The original purchase no longer simulates successfully.")
        valid = self.rpc("isBlockhashValid", [str(message.recent_blockhash), config])
        height = self.rpc("getBlockHeight", [config])
        if valid["value"] is not True or type(height) is not int or not 0 <= height <= quote["valid_height"]:
            raise ValueError("The purchase blockhash has expired.")
        final_quote, final_sheet = reviewed_order(self.path, intent, payer)
        if final_quote != quote or final_sheet != sheet or time.time() >= sheet["expires"]:
            raise ValueError("The purchase changed during preflight. Review it again.")
        return {**sheet, "transaction": encoded, "last_valid_block_height": quote["valid_height"]}

    def reconcile(self, intent):
        """Recover a finalized payment even if the wallet closed before reporting its signature."""
        self.check_network()
        with closing(self.connect()) as db:
            quote = db.execute("SELECT * FROM intents WHERE id=?", (intent,)).fetchone()
            known = db.execute("SELECT signature FROM submitted WHERE intent=?", (intent,)).fetchone()
        if not quote or quote["network"] != self.genesis:
            raise ValueError("Unknown intent on this network.")
        payer_key = Pubkey.from_string(quote["payer"])
        issued_bytes = bytes(Transaction.from_bytes(quote["wire"]).message)
        if known:
            try:
                state = self._settle_finalized(quote, known["signature"], reported=True)
            except SettlementMismatch:
                state = "pending"
            if state != "pending":
                return state
        options = {"commitment":"finalized","limit":100}
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS scan_progress(intent TEXT PRIMARY KEY, cursor TEXT NOT NULL)")
            previous = db.execute("SELECT cursor FROM scan_progress WHERE intent=?", (intent,)).fetchone()
        if previous:
            options["before"] = previous["cursor"]
        # Bound work per click. Continue older finalized history on the next click.
        for _ in range(2):
            history = self.rpc("getSignaturesForAddress", [quote["reference"], options])
            if not isinstance(history, list):
                raise ValueError("Reference history unavailable.")
            for entry in history:
                if entry["slot"] < quote["issued_slot"]:
                    break
                if not Signature.from_string(entry["signature"]).verify(payer_key, issued_bytes):
                    continue
                # Anyone can mention a public reference in an unrelated transaction.
                # Only the signature of the exact issued message can credit this intent.
                try:
                    state = self._settle_finalized(quote, entry["signature"], reported=False)
                except SettlementMismatch:
                    continue
                if state != "pending":
                    return state
            if len(history) < options["limit"] or history[-1]["slot"] < quote["issued_slot"]:
                with closing(self.connect()) as db, db:
                    db.execute("DELETE FROM scan_progress WHERE intent=?", (intent,))
                return "pending"
            options["before"] = history[-1]["signature"]
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO scan_progress VALUES (?,?)",(intent,options["before"]))
        return "pending"

    def settle(self, intent, signature):
        self.check_network()
        Signature.from_string(signature)
        with closing(self.connect()) as db:
            quote = db.execute("SELECT * FROM intents WHERE id=?", (intent,)).fetchone()
        if not quote or quote["network"] != self.genesis:
            raise ValueError("Unknown intent on this network.")
        issued = Transaction.from_bytes(quote["wire"]).message
        if not Signature.from_string(signature).verify(Pubkey.from_string(quote["payer"]), bytes(issued)):
            raise SettlementMismatch("Unrelated signature.")
        return self._settle_finalized(quote, signature, reported=True)

    def _settle_finalized(self, quote, signature, reported):
        intent = quote["id"]
        result = self.rpc("getTransaction", [signature, {"encoding":"base64", "commitment":"finalized", "maxSupportedTransactionVersion":0}])
        if result is None:
            return "pending"
        if not isinstance(result,dict) or type(result.get("slot")) is not int:
            raise SettlementMismatch("Invalid finalized transaction response.")
        meta = result.get("meta")
        def reject(reason):
            if reported:
                self.record_observation(intent, signature, result["slot"], "manual review", {"reason":reason})
            raise SettlementMismatch(reason)

        if not isinstance(meta,dict) or "err" not in meta or result["slot"] < quote["issued_slot"]:
            raise SettlementMismatch("Settlement failed or preceded the quote.")
        if meta["err"] is not None:
            self.record_observation(intent, signature, result["slot"], "failed", {"err":meta["err"]})
            return "failed"
        payload = result.get("transaction")
        if not isinstance(payload, list) or len(payload) != 2 or payload[1] != "base64" or meta.get("innerInstructions") not in (None, []):
            reject("Unexpected transaction format or nested instructions.")
        if result.get("version") not in (None, "legacy"):
            reject("This checkout accepts only the issued legacy transaction.")
        try:
            tx = Transaction.from_bytes(base64.b64decode(payload[0], validate=True))
            tx.verify()
        except Exception as exc:
            raise SettlementMismatch("Invalid transaction encoding or signature.") from exc
        issued = Transaction.from_bytes(quote["wire"])
        if len(tx.signatures) != 1 or str(tx.signatures[0]) != signature or bytes(tx.message) != bytes(issued.message):
            reject("Payment differs from the wallet quote.")
        fee, amount, service = int(quote["network_fee"]), int(quote["amount"]), int(quote["service_fee"])
        keys = [str(k) for k in tx.message.account_keys]
        expected = {quote["payer"]: -(fee + amount + service), quote["merchant"]: amount, quote["fee_recipient"]: service}
        before, after = meta.get("preBalances"), meta.get("postBalances")
        if type(meta.get("fee")) is not int or meta["fee"] != fee or not isinstance(before,list) or not isinstance(after,list) or len(keys) != len(before) or len(keys) != len(after):
            reject("Settlement fee or account count differs from quote.")
        if any(type(value) is not int or not 0 <= value < 2**64 for value in before+after):
            reject("Malformed account balances.")
        if any(after[i] - before[i] != expected.get(key,0) for i,key in enumerate(keys)):
            reject("Wallet balance deltas differ from quote.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT signature FROM entitlements WHERE intent=?", (intent,)).fetchone()
            if existing:
                if existing["signature"] != signature:
                    raise ValueError("Another signature already settled this intent.")
                return "already credited"
            details = {"network":self.genesis,"accounts":keys,"pre_balances":before,"post_balances":after,
                       "network_fee":fee,"reference":quote["reference"],"merchant_lamports":amount,"service_fee_lamports":service}
            db.execute("INSERT INTO entitlements VALUES (?,?,?)", (intent, signature, result["slot"]))
            db.execute("INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?)",
                       (intent, signature, result["slot"], "credited", json.dumps(details)))
        return "credited"

    def record_observation(self, intent, signature, slot, state, details):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)",
                       (intent,signature,slot,state,json.dumps(details)))


def recorded_status(db, quote):
    intent = quote["id"]
    credit = db.execute("SELECT signature,slot FROM entitlements WHERE intent=?", (intent,)).fetchone()
    if credit:
        return {"state":"credited","item":quote["item"],**dict(credit)}
    observed = db.execute("SELECT disposition AS state,signature,slot FROM observations WHERE intent=? AND disposition IN ('manual review','failed') ORDER BY slot DESC LIMIT 1",(intent,)).fetchone()
    if observed:
        return {"item":quote["item"],**dict(observed)}
    submitted = db.execute("SELECT signature FROM submitted WHERE intent=?", (intent,)).fetchone()
    if submitted:
        return {"state":"pending","item":quote["item"],**dict(submitted)}
    state = "expired awaiting reconciliation" if time.time() >= quote["expires"] else "awaiting wallet"
    return {"state":state,"item":quote["item"]}


def verified_amounts(quote):
    amount, fee, network = (int(quote[key]) for key in ("amount", "service_fee", "network_fee"))
    total = amount + fee + network
    if network < 0 or total >= 2**64:
        raise ValueError("Invalid purchase total.")
    wire = quote["wire"]
    unsigned = Transaction.from_bytes(wire)
    message = message_for(quote["payer"], quote["merchant"], quote["fee_recipient"], amount, fee,
                          quote["reference"], str(unsigned.message.recent_blockhash))
    if bytes(Transaction.new_unsigned(message)) != wire:
        raise ValueError("Purchase details differ from the issued transfer.")
    return amount, fee, network, total


def reviewed_order(database, intent, payer):
    """Read one consistent, payer-bound snapshot of a private devnet purchase."""
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        quote = db.execute("SELECT * FROM intents WHERE id=? AND network=? AND payer=?",
                           (intent, DEVNET_GENESIS, payer)).fetchone()
        if quote is None:
            raise LookupError("No matching purchase for the selected devnet account.")
        amount, fee, network, total = verified_amounts(quote)
        status = recorded_status(db, quote)
        return quote, {"intent": intent, "item": quote["item"], "payer": payer, "merchant": quote["merchant"],
                "fee_recipient": quote["fee_recipient"], "price": str(amount), "service_fee": str(fee),
                "network_fee": str(network), "total": str(total), "state": status["state"],
                "expires": quote["expires"], "slot": str(status.get("slot", 0))}


def purchase_review(database, intent, payer):
    return reviewed_order(database, intent, payer)[1]


class SettlementMismatch(ValueError):
    """The finalized transaction does not fulfill this immutable intent."""


class ExistingOrder(ValueError):
    def __init__(self, intent):
        self.intent = intent
        super().__init__(f"Order already issued. Reconcile the existing intent {intent}.")


def main():
    parser = argparse.ArgumentParser(description="Prepare and reconcile private devnet shop orders.")
    parser.add_argument("--database", required=True, help="Private SQLite receipt database")
    commands = parser.add_subparsers(dest="action", required=True)
    quote = commands.add_parser("quote", help="Simulate and save one unsigned devnet purchase")
    quote.add_argument("--order", required=True, help="Stable game purchase ID")
    for key in ("payer", "merchant", "fee-recipient"):
        quote.add_argument("--"+key, required=True, help="Public devnet address")
    quote.add_argument("--price-lamports", type=int, required=True)
    quote.add_argument("--fee-lamports", type=int, required=True)
    status = commands.add_parser("status", help="Read the local receipt state")
    status.add_argument("intent")
    preflight = commands.add_parser("preflight", help="Recheck the exact existing unsigned devnet purchase for a wallet")
    preflight.add_argument("intent")
    preflight.add_argument("--payer", required=True, help="Public address selected by the player")
    reconcile = commands.add_parser("reconcile", help="Verify finalized settlement on devnet")
    reconcile.add_argument("intent")
    reconcile.add_argument("--signature", help="Known wallet signature, if available")
    args = parser.parse_args()
    checkout = Checkout(args.database)
    try:
        if args.action == "quote":
            result = checkout.issue(args.order,args.payer,args.merchant,args.fee_recipient,args.price_lamports,args.fee_lamports)
        elif args.action == "status":
            result = checkout.status(args.intent)
        elif args.action == "preflight":
            result = checkout.preflight(args.intent, args.payer)
        else:
            if args.signature:
                checkout.remember_signature(args.intent,args.signature)
            checkout.reconcile(args.intent)
            result = checkout.status(args.intent)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, sqlite3.Error, LookupError, TypeError) as exc:
        sys.exit(f"Checkout unavailable. {exc}")


if __name__ == "__main__":
    main()
