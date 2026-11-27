"""Read a public account on Solana devnet for the single-player wallet display."""

import argparse
from datetime import UTC, datetime
import json
from http.client import HTTPException
from pathlib import Path
import random
import sqlite3
import sys
import time
from contextlib import closing
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEVNET_URL = "https://api.devnet.solana.com"
DEVNET_GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
LAMPORTS_PER_SOL = 1_000_000_000


def public_address(value):
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        raise ValueError("Enter a 32-byte Solana public address in base58.")
    number = 0
    for char in value:
        digit = BASE58.find(char)
        if digit < 0:
            raise ValueError("The public address contains an invalid base58 character.")
        number = number * 58 + digit
    leading_zeros = len(value) - len(value.lstrip("1"))
    if leading_zeros + (number.bit_length() + 7) // 8 != 32:
        raise ValueError("The public address must decode to 32 bytes.")
    return value


def read_rpc(method, params, *, deadline=None, stopped=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = Request(DEVNET_URL, data=body, headers={"Content-Type": "application/json"})
    for attempt in range(3):
        remaining = deadline - time.monotonic() if deadline is not None else 8
        if remaining <= 0 or (stopped and stopped.is_set()):
            raise TimeoutError("Session refresh ended.")
        try:
            with urlopen(request, timeout=min(8, remaining)) as response:
                data = json.load(response)
            break
        except HTTPError as exc:
            if exc.code != 429 or attempt == 2:
                raise
            delay = 2**attempt + random.uniform(0, .25)
            if deadline is not None:
                delay = max(0, min(delay, deadline - time.monotonic()))
            if stopped is None:
                time.sleep(delay)
            else:
                stopped.wait(delay)
    if not isinstance(data, dict) or data.get("jsonrpc") != "2.0" or data.get("id") != 1 or "result" not in data or "error" in data:
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code", "invalid response") if isinstance(error, dict) else "invalid response"
        raise ValueError(f"Devnet could not complete {method} ({code}).")
    return data["result"]


def read_balance(address, rpc=read_rpc, min_slot=None):
    address = public_address(address)
    if rpc("getGenesisHash", []) != DEVNET_GENESIS:
        raise ValueError("RPC network identity differs from Solana devnet.")
    config = {"commitment": "finalized"}
    if min_slot is not None:
        config["minContextSlot"] = min_slot
    result = rpc("getBalance", [address, config])
    if not isinstance(result, dict) or not isinstance(result.get("context"), dict):
        raise ValueError("Devnet returned an invalid balance response.")
    slot, amount = result["context"].get("slot"), result.get("value")
    if any(type(value) is not int or not 0 <= value < 2**64 for value in (slot, amount)):
        raise ValueError("Invalid devnet slot or lamport amount.")
    if min_slot is not None and slot < min_slot:
        raise ValueError("Devnet returned an older finalized slot.")
    whole, fraction = divmod(amount, LAMPORTS_PER_SOL)
    return {
        "network": "devnet", "genesis_hash": DEVNET_GENESIS, "public_address": address,
        "commitment": "finalized", "slot": slot, "lamports": str(amount),
        "sol": f"{whole}.{fraction:09d}".rstrip("0").rstrip("."),
        "read_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def cached_read(address, path, rpc=read_rpc, min_slot=None):
    """Keep the last good read for each address. Freshness never survives a failed RPC read."""
    address = public_address(address)
    with closing(sqlite3.connect(path, timeout=8)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS snapshots (address TEXT PRIMARY KEY, slot TEXT NOT NULL, payload TEXT NOT NULL)")
        row = db.execute("SELECT slot FROM snapshots WHERE address=?", (address,)).fetchone()
        try:
            if row:
                min_slot = max(int(row[0]), min_slot or 0)
            fresh = read_balance(address, rpc, min_slot)
            db.execute("""INSERT INTO snapshots VALUES (?,?,?) ON CONFLICT(address) DO UPDATE SET
                          slot=excluded.slot,payload=excluded.payload WHERE excluded.slot>=snapshots.slot""",
                       (address, str(fresh["slot"]).zfill(20), json.dumps(fresh)))
        except (ValueError, HTTPException, OSError) as exc:
            saved = db.execute("SELECT payload FROM snapshots WHERE address=?", (address,)).fetchone()
            if not saved:
                raise
            return {**json.loads(saved[0]), "cached": True, "refresh_error": str(exc)}
        saved = json.loads(db.execute("SELECT payload FROM snapshots WHERE address=?", (address,)).fetchone()[0])
        return {**saved, "cached": saved["slot"] > fresh["slot"]}


def publish_view(path, lines):
    """The offline SDK overlay reads one complete, printable snapshot at a time."""
    target = Path(path)
    with NamedTemporaryFile(dir=target.parent, mode="w", encoding="ascii", delete=False) as temp:
        staged = Path(temp.name)
        temp.write("\n".join(lines) + "\n")
    try:
        for attempt in range(4):
            try:
                staged.replace(target)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(.05)
    finally:
        staged.unlink(missing_ok=True)


def publish_balance(address, path, rpc=read_rpc, min_slot=None):
    try:
        snapshot = cached_read(address, str(path)+".sqlite", rpc, min_slot)
        epoch = int(datetime.fromisoformat(snapshot["read_at"]).timestamp())
        publish_view(path, ["1", DEVNET_GENESIS, address, snapshot["lamports"],
                            str(snapshot["slot"]), str(epoch), "cached" if snapshot["cached"] else "fresh"])
        return snapshot
    except (ValueError, HTTPException, OSError, sqlite3.Error):
        publish_view(path, ["unavailable"])
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", help="Public address to watch on devnet")
    parser.add_argument("--overlay-file", help="Publish a snapshot for the private game's watch-only panel.")
    args = parser.parse_args()
    try:
        snapshot = publish_balance(args.address, args.overlay_file) if args.overlay_file else read_balance(args.address)
        print(json.dumps(snapshot, indent=2))
    except (ValueError, URLError, OSError) as exc:
        if args.overlay_file:
            try:
                publish_view(args.overlay_file, ["unavailable"])
            except OSError:
                pass
        sys.exit(f"Balance unavailable. {exc}")
