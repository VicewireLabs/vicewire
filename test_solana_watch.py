import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock

from solana_watch import DEVNET_GENESIS, public_address, read_balance, cached_read


ADDRESS = "2UWuPRCUZHgDt4PdiarRx8YPBD5gUMaVA5EcPeg1sVzL"


class WatchAccountTest(unittest.TestCase):
    def test_raw_lamports_stay_exact(self):
        for lamports, display in [(0, "0"), (5, "0.000000005"), (1_000_000_000, "1"),
                                  (2**53+1, "9007199.254740993"), (2**64-1, "18446744073.709551615")]:
            rpc = Mock(side_effect=[DEVNET_GENESIS, {"context": {"slot": 123}, "value": lamports}])
            result = read_balance(ADDRESS, rpc)
            self.assertEqual(result["sol"], display)
            self.assertEqual(result["lamports"], str(lamports))
            self.assertEqual(result["slot"], 123)
            rpc.assert_called_with("getBalance", [ADDRESS, {"commitment": "finalized"}])

    def test_wrong_cluster_never_reads_balance(self):
        rpc = Mock(return_value="other network")
        with self.assertRaises(ValueError):
            read_balance(ADDRESS, rpc)
        rpc.assert_called_once_with("getGenesisHash", [])

    def test_invalid_addresses_fail_before_network(self):
        for address in ["", "1"*33, "z"*44, "0"*32, " " + ADDRESS]:
            rpc = Mock()
            with self.assertRaises(ValueError):
                read_balance(address, rpc)
            rpc.assert_not_called()
        self.assertEqual(public_address("1"*32), "1"*32)

    def test_malformed_response_and_outages_never_become_zero(self):
        for response in [{}, {"value": False, "context": {"slot": 1}},
                         {"value": -1, "context": {"slot": 1}}, {"value": 1, "context": {"slot": None}}]:
            with self.assertRaises(ValueError):
                read_balance(ADDRESS, Mock(side_effect=[DEVNET_GENESIS, response]))
        with self.assertRaises(TimeoutError):
            read_balance(ADDRESS, Mock(side_effect=TimeoutError()))

    def test_snapshot_cannot_go_backwards_and_failure_keeps_timestamp(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"cache.db"
            fresh = cached_read(ADDRESS, path, Mock(side_effect=[DEVNET_GENESIS, {"context":{"slot":5},"value":18}]))
            old = Mock(side_effect=[DEVNET_GENESIS, {"context":{"slot":4},"value":1}])
            cached = cached_read(ADDRESS, path, old)
            old.assert_called_with("getBalance", [ADDRESS, {"commitment":"finalized", "minContextSlot":5}])
            self.assertTrue(cached["cached"])
            self.assertEqual(cached["slot"], 5)
            self.assertEqual(cached["read_at"], fresh["read_at"])
            self.assertEqual(cached_read(ADDRESS, path, Mock(side_effect=TimeoutError()))["lamports"], "18")
