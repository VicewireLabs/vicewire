"""Publish a private devnet order to the offline wallet panel."""

import argparse
from contextlib import closing
from functools import partial
from http.client import HTTPException
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time

from solana_checkout import Checkout, verified_amounts
from solana_watch import DEVNET_GENESIS, public_address, publish_balance, publish_view, read_rpc


TERMINAL_STATES = {"credited", "failed", "manual review"}
READ_ERRORS = (ValueError, OSError, HTTPException, sqlite3.Error, KeyError, TypeError, IndexError)


def publish_order(checkout, intent, address, destination, refresh=False):
    refresh_error = None
    try:
        if checkout.genesis != DEVNET_GENESIS:
            raise ValueError("The game panel only displays devnet orders.")
        public_address(address)
        with closing(checkout.connect()) as db:
            order = db.execute("SELECT * FROM intents WHERE id=? AND payer=? AND network=?",
                               (intent, address, DEVNET_GENESIS)).fetchone()
        if order is None:
            raise ValueError("No matching devnet order for this watched address.")
        amount, service, network, _ = verified_amounts(order)
        status = checkout.status(intent)
        if refresh and status["state"] not in TERMINAL_STATES:
            try:
                checkout.reconcile(intent)
            except READ_ERRORS as exc:
                refresh_error = exc
            status = checkout.status(intent)
        displayed_state = status["state"]
        if refresh_error and displayed_state not in TERMINAL_STATES:
            displayed_state = "settlement unavailable"
        caption = "".join(c if c.isascii() and (c.isalnum() or c in " ._-") else " " for c in order["item"]).strip()
        if len(caption) > 35:
            caption = caption[:32]+"..."
        publish_view(destination, ["1", DEVNET_GENESIS, address, intent, caption or "Purchase",
                                   order["merchant"], order["fee_recipient"], str(amount),
                                   str(service), str(network), displayed_state,
                                   str(status.get("slot", 0)), str(order["expires"])])
    except READ_ERRORS:
        publish_view(destination, ["unavailable"])
        raise
    if refresh_error is not None and displayed_state == "settlement unavailable":
        raise refresh_error
    return status


def watch_order(checkout, intent, address, destination, wallet_file, stopped, clock=time.monotonic, deadline=None):
    """Recheck one existing order while the launcher's pipe stays open, for up to five minutes."""
    if deadline is None:
        deadline = clock() + 300
    interval = 10
    receipt_slot = None
    while not stopped.is_set() and clock() < deadline:
        try:
            if receipt_slot is None:
                status = publish_order(checkout, intent, address, destination, refresh=True)
                if status["state"] in TERMINAL_STATES:
                    if not wallet_file:
                        return
                    receipt_slot = status["slot"]
            if receipt_slot is not None:
                snapshot = publish_balance(address, wallet_file, checkout.rpc, min_slot=receipt_slot)
                if not snapshot["cached"] and snapshot["slot"] >= receipt_slot:
                    return
            interval = 10
        except READ_ERRORS:
            interval = min(40, interval * 2)
        stopped.wait(max(0, min(interval, deadline - clock())))


def watch_until_pipe_closes(checkout, args):
    stopped = threading.Event()

    def read_stop_signal():
        try:
            # Use an unbuffered OS read so Python shutdown never waits for a buffered stdin lock.
            os.read(sys.stdin.fileno(), 1)
        finally:
            stopped.set()

    threading.Thread(target=read_stop_signal, daemon=True).start()
    deadline = time.monotonic() + 300
    checkout.rpc = partial(read_rpc, deadline=deadline, stopped=stopped)
    watch_order(checkout, args.intent, args.address, args.out, args.wallet_file, stopped, deadline=deadline)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--intent", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--refresh", action="store_true", help="Check for finalized settlement on devnet.")
    parser.add_argument("--watch", action="store_true", help="Monitor this order until the launcher closes stdin.")
    parser.add_argument("--wallet-file", type=Path, help="Refresh the payer balance after observed settlement.")
    parser.add_argument("--error-log", type=Path, help="Record a background session failure for the launcher.")
    args = parser.parse_args()
    checkout = None
    try:
        if not args.database.is_file():
            publish_view(args.out, ["unavailable"])
            raise ValueError("The checkout database does not exist.")
        checkout = Checkout(args.database)
        if args.watch:
            watch_until_pipe_closes(checkout, args)
            return
        status = publish_order(checkout, args.intent, args.address, args.out, args.refresh)
        if args.refresh and args.wallet_file and status["state"] in TERMINAL_STATES:
            try:
                publish_balance(args.address, args.wallet_file, checkout.rpc, min_slot=status["slot"])
            except READ_ERRORS as exc:
                print(f"Balance refresh unavailable ({type(exc).__name__}).", file=sys.stderr)
        print(json.dumps(status, indent=2))
    except Exception as exc:
        if args.watch and args.error_log:
            with args.error_log.open("a", encoding="utf-8") as log:
                log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {type(exc).__name__}\n")
        try:
            if checkout is None:
                publish_view(args.out, ["unavailable"])
        except OSError:
            pass
        sys.exit(f"Purchase unavailable. {exc}")


if __name__ == "__main__":
    main()
