import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
import unittest

from solders.hash import Hash
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import Transaction

from solana_checkout import Checkout, ExistingOrder, SettlementMismatch, message_for, purchase_review
from solana_watch import DEVNET_GENESIS, publish_balance
from solana_order_view import publish_order, watch_order


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"orders.sqlite"
        self.payer = Keypair()
        self.accounts = [str(self.payer.pubkey()), str(Keypair().pubkey()), str(Keypair().pubkey())]
        self.blockhash = Hash.new_unique()
        self.bid = 100_000
        self.fee = 2_000
        self.account_balance = 10_000_000
        self.genesis = DEVNET_GENESIS
        self.result = None
        self.history = []
        self.shop = Checkout(self.db, self.rpc)

    def rpc(self, method, params):
        funded = {"owner":str(Pubkey.default()), "executable":False,"data":["","base64"],"lamports":self.account_balance}
        replies = {
            "getGenesisHash":self.genesis, "getFeeForMessage":{"value":5_000},
            "getLatestBlockhash":{"context":{"slot":50},"value":{"blockhash":str(self.blockhash),"lastValidBlockHeight":120}},
            "getMultipleAccounts":{"value":[funded]*3},"getMinimumBalanceForRentExemption":1_000,
            "simulateTransaction":{"value":{"err":None}}, "getTransaction":self.result,
            "getSignaturesForAddress":self.history,
        }
        return replies[method]

    def issue(self):
        return self.shop.issue("order-1", *self.accounts, self.bid, self.fee)

    def test_purchase_review_matches_issued_message_and_does_not_credit(self):
        order = self.issue()
        view = purchase_review(self.db, order["id"], self.accounts[0])
        self.assertEqual(view["total"], str(self.bid + self.fee + 5000))
        self.assertEqual(view["state"], "awaiting wallet")
        with self.assertRaises(LookupError):
            purchase_review(self.db, order["id"], self.accounts[1])
        with closing(self.shop.connect()) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM entitlements").fetchone()[0], 0)
            db.execute("UPDATE intents SET service_fee='100' WHERE id=?", (order["id"],))
        with self.assertRaisesRegex(ValueError, "issued transfer"):
            purchase_review(self.db, order["id"], self.accounts[0])
        panel = self.db.parent / "order-view.txt"
        with self.assertRaisesRegex(ValueError, "issued transfer"):
            publish_order(self.shop, order["id"], self.accounts[0], panel, True)
        self.assertEqual(panel.read_text().splitlines(), ["unavailable"])

    def test_preflight_returns_exact_original_unsigned_bytes(self):
        order = self.issue()
        def rpc(method, params):
            if method == "isBlockhashValid":
                self.assertEqual(params[0], str(self.blockhash))
                return {"value": True}
            if method == "getBlockHeight":
                return 119
            if method == "simulateTransaction":
                self.assertEqual(params[0], order["transaction"])
                self.assertFalse(params[1]["replaceRecentBlockhash"])
            return self.rpc(method, params)
        self.shop.rpc = rpc
        result = self.shop.preflight(order["id"], self.accounts[0])
        self.assertEqual(result["transaction"], order["transaction"])
        self.assertEqual(result["last_valid_block_height"], 120)
        with self.assertRaises(LookupError):
            self.shop.preflight(order["id"], self.accounts[1])

    def test_preflight_refuses_stale_fee_simulation_or_blockhash(self):
        order = self.issue()
        replies = {"getFeeForMessage":{"value":5000}, "getBlockHeight":119,
                   "isBlockhashValid":{"value":True}, "simulateTransaction":{"value":{"err":None}}}
        self.shop.rpc = lambda method, params: replies[method] if method in replies else self.rpc(method, params)
        for method, value in (("getFeeForMessage", {"value":5001}), ("getBlockHeight",121),
                              ("isBlockhashValid",{"value":False}), ("simulateTransaction",{"value":{"err":"failed"}})):
            with self.subTest(method=method):
                previous, replies[method] = replies[method], value
                with self.assertRaises(ValueError):
                    self.shop.preflight(order["id"], self.accounts[0])
                replies[method] = previous
        self.assertEqual(self.shop.status(order["id"])["state"], "awaiting wallet")

    def test_preflight_refuses_an_order_submitted_during_simulation(self):
        order = self.issue()
        def rpc(method, params):
            if method == "isBlockhashValid":
                self.shop.remember_signature(order["id"], self.land(order))
                return {"value":True}
            if method == "getBlockHeight":
                return 119
            return self.rpc(method, params)
        self.shop.rpc = rpc
        with self.assertRaisesRegex(ValueError, "changed during preflight"):
            self.shop.preflight(order["id"], self.accounts[0])
        with self.assertRaisesRegex(ValueError, "awaiting its wallet"):
            self.shop.preflight(order["id"], self.accounts[0])

    def test_purchase_review_returns_finalized_receipt_slot(self):
        order = self.issue()
        signature = self.land(order)
        self.shop.settle(order["id"], signature)
        view = purchase_review(self.db, order["id"], self.accounts[0])
        self.assertEqual((view["state"], view["slot"]), ("credited", "53"))

    def test_order_view_matches_watched_payer_and_verified_settlement(self):
        order = self.issue()
        intent = order["id"]
        destination = self.db.parent / "order-view.txt"
        address = self.accounts[0]
        self.assertEqual(publish_order(self.shop,intent,address,destination)["state"], "awaiting wallet")
        fields = destination.read_text().splitlines()
        self.assertEqual(fields[5:10],[self.accounts[1],self.accounts[2],str(self.bid),str(self.fee),"5000"])
        with self.assertRaises(ValueError):
            publish_order(self.shop,intent,self.accounts[1],destination,True)
        self.assertEqual(destination.read_text().splitlines(),["unavailable"])
        self.land(order)
        result = publish_order(self.shop,intent,address,destination,True)
        self.assertEqual(result["state"],"credited")
        self.assertEqual(destination.read_text().splitlines()[10:12],["credited","53"])

    def test_order_view_keeps_caption_separate_from_status_and_closes_on_rpc_error(self):
        order = self.shop.issue("Paid / finalized slot 9",*self.accounts,self.bid,self.fee)
        destination = self.db.parent / "order-view.txt"
        publish_order(self.shop,order["id"],self.accounts[0],destination)
        fields = destination.read_text().splitlines()
        self.assertNotIn("/",fields[4])
        self.assertEqual(fields[10],"awaiting wallet")
        self.genesis = "wrong cluster"
        with self.assertRaises(ValueError):
            publish_order(self.shop,order["id"],self.accounts[0],destination,True)
        self.assertEqual(destination.read_text().splitlines()[10], "settlement unavailable")


    def test_session_watch_recovers_payment_and_refreshes_wallet_at_receipt_slot(self):
        order = self.issue()
        panel = self.db.parent / "order-view.txt"
        wallet = self.db.parent / "wallet-view.txt"
        stop = Mock()
        stop.is_set.return_value = False
        def settle_after_first_read(seconds):
            self.assertEqual(seconds, 10)
            self.assertEqual(panel.read_text().splitlines()[10], "awaiting wallet")
            self.land(order)
        stop.wait.side_effect = settle_after_first_read
        def rpc(method, params):
            if method == "getBalance":
                self.assertEqual(params, [self.accounts[0], {"commitment": "finalized", "minContextSlot": 53}])
                return {"context": {"slot": 54}, "value": 111}
            return self.rpc(method, params)
        self.shop.rpc = rpc
        watch_order(self.shop, order["id"], self.accounts[0], panel, wallet, stop)
        self.assertEqual(panel.read_text().splitlines()[10:12], ["credited", "53"])
        self.assertEqual(wallet.read_text().splitlines()[2:5], [self.accounts[0], "111", "54"])
        stop.wait.assert_called_once()

    def test_session_watch_exits_on_close_after_rpc_outage(self):
        order = self.issue()
        panel = self.db.parent / "order-view.txt"
        self.genesis = "wrong cluster"
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        watch_order(self.shop, order["id"], self.accounts[0], panel, None, stop)
        stop.wait.assert_called_once_with(20)
        fields = panel.read_text().splitlines()
        self.assertEqual(fields[5:10], [self.accounts[1], self.accounts[2], str(self.bid), str(self.fee), "5000"])
        self.assertEqual(fields[10], "settlement unavailable")

    def test_final_receipt_survives_balance_rpc_returning_older_slot(self):
        order = self.issue()
        self.land(order)
        panel = self.db.parent / "order-view.txt"
        wallet = self.db.parent / "wallet-view.txt"
        slots = iter([50, 52, 54])
        def rpc(method, params):
            if method == "getBalance":
                return {"context": {"slot": next(slots)}, "value": 999}
            return self.rpc(method, params)
        self.shop.rpc = rpc
        publish_balance(self.accounts[0], wallet, rpc)
        stop = Mock()
        stop.is_set.return_value = False
        def check_pending_balance(seconds):
            self.assertEqual(panel.read_text().splitlines()[10:12], ["credited", "53"])
            self.assertEqual(wallet.read_text().splitlines()[4::2], ["50", "cached"])
        stop.wait.side_effect = check_pending_balance
        watch_order(self.shop, order["id"], self.accounts[0], panel, wallet, stop)
        self.assertEqual(panel.read_text().splitlines()[10:12], ["credited", "53"])
        self.assertEqual(wallet.read_text().splitlines()[4::2], ["54", "fresh"])
        self.assertEqual(self.shop.status(order["id"])["state"], "credited")
        stop.wait.assert_called_once()

    def test_watch_recovers_after_truncated_and_malformed_history(self):
        order = self.issue()
        panel = self.db.parent / "order-view.txt"
        self.land(order)
        replies = iter([IncompleteRead(b""), [{}], self.history])
        def rpc(method, params):
            if method == "getSignaturesForAddress":
                reply = next(replies)
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return self.rpc(method, params)
        self.shop.rpc = rpc
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda seconds: self.assertEqual(panel.read_text().splitlines()[10], "settlement unavailable")
        watch_order(self.shop, order["id"], self.accounts[0], panel, None, stop)
        self.assertEqual(stop.wait.call_count, 2)
        self.assertEqual(panel.read_text().splitlines()[10:12], ["credited", "53"])

    def test_manual_review_refreshes_wallet_without_credit(self):
        order = self.issue()
        sig = self.land(order)
        self.result["meta"]["fee"] += 1
        with self.assertRaises(SettlementMismatch):
            self.shop.settle(order["id"], sig)
        panel = self.db.parent / "order-view.txt"
        wallet = self.db.parent / "wallet-view.txt"
        def rpc(method, params):
            if method == "getBalance":
                self.assertEqual(params[1]["minContextSlot"], 53)
                return {"context": {"slot": 53}, "value": 300}
            return self.rpc(method, params)
        self.shop.rpc = rpc
        stop = Mock()
        stop.is_set.return_value = False
        watch_order(self.shop, order["id"], self.accounts[0], panel, wallet, stop)
        self.assertEqual(panel.read_text().splitlines()[10], "manual review")
        self.assertEqual(wallet.read_text().splitlines()[3:5], ["300", "53"])

    def test_session_watch_stops_at_deadline_with_expired_unsettled_order(self):
        order = self.issue()
        with closing(self.shop.connect()) as db, db:
            db.execute("UPDATE intents SET expires=0 WHERE id=?", (order["id"],))
        panel = self.db.parent / "order-view.txt"
        stop = Mock()
        stop.is_set.return_value = False
        clock = Mock(side_effect=[0, 299, 299, 300])
        watch_order(self.shop, order["id"], self.accounts[0], panel, None, stop, clock)
        stop.wait.assert_called_once_with(1)
        self.assertEqual(panel.read_text().splitlines()[10], "expired awaiting reconciliation")

    def test_refresh_timeout_preserves_verified_local_quote(self):
        order = self.issue()
        panel = self.db.parent / "order-view.txt"
        self.shop.rpc = Mock(side_effect=TimeoutError("deadline"))
        stop = Mock()
        stop.is_set.return_value = False
        clock = Mock(side_effect=[0, 299, 301, 301])
        watch_order(self.shop, order["id"], self.accounts[0], panel, None, stop, clock)
        fields = panel.read_text().splitlines()
        self.assertEqual(fields[2:4], [self.accounts[0], order["id"]])
        self.assertEqual(fields[5:11], [*self.accounts[1:], str(self.bid), str(self.fee), "5000", "settlement unavailable"])

    def land(self, order, altered=False):
        unsigned = Transaction.from_bytes(base64.b64decode(order["transaction"]))
        if altered:
            altered_message = message_for(*self.accounts, self.bid, self.fee+1, order["reference"], str(self.blockhash))
            unsigned = Transaction.new_unsigned(altered_message)
        unsigned.sign([self.payer], self.blockhash)
        deltas = dict(zip(self.accounts, [-(self.bid+self.fee+5_000), self.bid, self.fee]))
        keys = unsigned.message.account_keys
        self.result = {"slot":53, "version":"legacy","transaction":[base64.b64encode(bytes(unsigned)).decode(),"base64"],
                       "meta":{"err":None,"fee":5_000,"innerInstructions":[],
                               "preBalances":[10_000_000 for _ in keys],
                               "postBalances":[10_000_000+deltas.get(str(k),0) for k in keys]}}
        signature = str(unsigned.signatures[0])
        self.history = [{"signature":signature, "slot":53, "err":None}]
        return signature

    def test_reference_recovers_after_restart_and_concurrent_checks_credit_once(self):
        order = self.issue()
        self.land(order)
        def verify(_):
            return Checkout(self.db, self.rpc).reconcile(order["id"])
        with ThreadPoolExecutor(4) as pool:
            result = list(pool.map(verify,range(4)))
        self.assertCountEqual(result, ["credited"]+["already credited"]*3)
        with closing(self.shop.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM entitlements").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM observations WHERE disposition='credited'").fetchone()[0],1)

    def test_repeat_issue_and_pending_signature_never_create_another_quote(self):
        order = self.issue()
        signature = self.land(order)
        self.result, self.history = None, []
        self.shop.remember_signature(order["id"],signature)
        self.assertEqual(self.shop.reconcile(order["id"]), "pending")
        with self.assertRaises(ExistingOrder) as repeated:
            self.issue()
        self.assertEqual(repeated.exception.intent,order["id"])

    def test_changed_message_even_with_matching_deltas_is_rejected(self):
        order = self.issue()
        signature = self.land(order, altered=True)
        with self.assertRaises(SettlementMismatch):
            self.shop.settle(order["id"],signature)
        with closing(self.shop.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM entitlements").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0],0)

    def test_wrong_network_insufficient_balance_and_bad_delta(self):
        self.genesis = "wrong network"
        with self.assertRaises(ValueError):
            self.issue()
        self.genesis = DEVNET_GENESIS
        self.account_balance = 1_100
        with self.assertRaises(ValueError):
            self.issue()
        self.account_balance = 10_000_000
        order = self.issue()
        signature = self.land(order)
        self.result["meta"]["postBalances"][0] += 1
        with self.assertRaises(SettlementMismatch):
            self.shop.settle(order["id"],signature)

    def test_late_finality_still_settles_issued_payment(self):
        order = self.issue()
        signature = self.land(order)
        with closing(self.shop.connect()) as db, db:
            db.execute("UPDATE intents SET expires=0 WHERE id=?", (order["id"],))
        self.assertEqual(self.shop.settle(order["id"],signature), "credited")

    def test_failed_nested_and_versioned_transactions_cannot_grant(self):
        order = self.issue()
        signature = self.land(order)
        for key, value in [("innerInstructions",[{"index":0}]), ("fee",4999)]:
            old = self.result["meta"][key]
            self.result["meta"][key] = value
            with self.assertRaises(SettlementMismatch):
                self.shop.settle(order["id"],signature)
            self.result["meta"][key] = old
        self.result["version"] = 0
        with self.assertRaises(SettlementMismatch):
            self.shop.settle(order["id"],signature)
        self.assertEqual(self.shop.status(order["id"])["state"], "manual review")

    def test_failed_finalized_signature_has_a_receipt_but_no_entitlement_or_reissue(self):
        order = self.issue()
        sig = self.land(order)
        failure = {"InstructionError":[0,1]}
        self.result["meta"]["err"] = failure
        self.history[0]["err"] = failure
        self.assertEqual(self.shop.reconcile(order["id"]), "failed")
        self.assertEqual(self.shop.status(order["id"])["signature"],sig)
        self.assertEqual(self.shop.status(order["id"])["state"],"failed")
        with self.assertRaises(ExistingOrder):
            self.issue()
        with closing(self.shop.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM entitlements").fetchone()[0],0)

    def test_known_pending_signature_is_immutable(self):
        order = self.issue()
        sig = self.land(order)
        self.shop.remember_signature(order["id"],sig)
        self.shop.remember_signature(order["id"],sig)
        other = str(Keypair().sign_message(b"another transaction"))
        with self.assertRaises(ValueError):
            self.shop.remember_signature(order["id"],other)
        self.assertEqual(self.shop.status(order["id"])["signature"],sig)

    def test_foreign_signature_cannot_be_pinned_or_poison_reference_status(self):
        order = self.issue()
        unrelated = self.land(order, altered=True)
        with self.assertRaises(ValueError):
            self.shop.remember_signature(order["id"],unrelated)
        self.assertEqual(self.shop.reconcile(order["id"]), "pending")
        self.assertEqual(self.shop.status(order["id"])["state"], "awaiting wallet")
        self.land(order)
        self.assertEqual(self.shop.reconcile(order["id"]), "credited")

    def test_wallet_change_cannot_buy_the_same_order_twice(self):
        order = self.issue()
        other = str(Keypair().pubkey())
        with self.assertRaises(ExistingOrder) as prior:
            self.shop.issue("order-1", other, *self.accounts[1:], self.bid, self.fee)
        self.assertEqual(prior.exception.intent,order["id"])
        with self.assertRaises(ValueError):
            self.shop.issue(" order-1", other, *self.accounts[1:], self.bid, self.fee)

    def test_local_constructor_rejects_public_clusters_and_mismatch(self):
        from solana_checkout import PUBLIC_NETWORKS
        for network in PUBLIC_NETWORKS:
            with self.assertRaises(ValueError):
                Checkout.for_local_test(self.db,self.rpc,network)
        with self.assertRaises(ValueError):
            Checkout.for_local_test(self.db,self.rpc,"other local genesis")

    def test_paginated_reconciliation_resumes_without_fetching_unrelated_transfers(self):
        order = self.issue()
        real = self.land(order)
        unrelated = Keypair()
        entries = [{"slot":53,"err":None,"signature":str(unrelated.sign_message(str(i).encode()))} for i in range(205)]
        entries.append({"slot":53,"err":None,"signature":real})
        fetches = []
        def paged(method, params):
            if method == "getSignaturesForAddress":
                cursor = params[1].get("before")
                start = next((i+1 for i,row in enumerate(entries) if row["signature"]==cursor),0)
                return entries[start:start+100]
            if method == "getTransaction":
                fetches.append(params[0])
            return self.rpc(method,params)
        self.assertEqual(Checkout(self.db,paged).reconcile(order["id"]), "pending")
        self.assertEqual(Checkout(self.db,paged).reconcile(order["id"]), "credited")
        self.assertEqual(fetches,[real])
