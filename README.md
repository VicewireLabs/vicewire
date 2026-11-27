# Vicewire

Vicewire is a game wallet companion for Solana devnet. A player can pair a public address, see a finalized SOL balance and review a merchant checkout with a separate service fee. A standalone reward rehearsal tests what happens when the same simulated mission completion arrives four times.

In the public rehearsal, the player received **0.002 test SOL once**. Story Mode still awards ordinary game cash. The test used a faucet-funded treasury and a generated wallet. [Finalized devnet receipt](https://explorer.solana.com/tx/44XwNDhiLtd5k3iNzgRJmwYjYqukPJwNH4a4QHpML38rvFYJMgp2En7JnSh7ta3aNNCXCLqobCvCqcqGxMmra6hL?cluster=devnet) · [Evidence and independent verifier](https://github.com/VicewireLabs/proof)

## Try it without a game or wallet

With [uv](https://docs.astral.sh/uv/) installed, run:

```sh
git clone https://github.com/VicewireLabs/vicewire.git
cd vicewire
uv sync --frozen --python 3.13
uv run --frozen python -m unittest discover -p "test_solana*.py"
uv run --frozen python solana_pair.py --preview
```

Open **http://localhost:19466** for the wallet companion preview. The tests exercise pairing, quoting, reconciliation, wallet changes, concurrent claims and recovery with local fixtures. Preview mode requires no RPC key and requests no signature.

To reproduce the payout on your own machine, run a fresh Solana test validator on loopback port 18996 and leave it running. Use a dedicated test ledger. In a second terminal in this repository:

```sh
uv run --frozen python solana_reward_rehearsal.py --network local
```

The script creates disposable identities, asks the local faucet for funds and prints the finalized receipt and balance changes. On a successful run, `concurrent_completions` is 4 and `recipient_history_count` is 1. A Linux or WSL validator can be started with `solana-test-validator --ledger ./test-ledger --rpc-port 18996 --bind-address 127.0.0.1`.

## Integration source

| Component | Entry point | What it does |
|---|---|---|
| Balance reader | [solana_watch.py](solana_watch.py) | Checks devnet identity, reads finalized SOL balances and publishes a wallet snapshot. |
| Wallet companion | [solana_pair.py](solana_pair.py) and [browser assets](solana_pair/) | Serves a short-lived loopback pairing session. Active pairing uses Brave on Windows. Selecting an address grants view access. |
| Checkout | [solana_checkout.py](solana_checkout.py) | Builds an unsigned native SOL quote and verifies finalized transfers against the recorded payment and fee. `python solana_checkout.py --help` lists the commands. |
| Purchase display | [solana_order_view.py](solana_order_view.py) | Tracks a payer-specific order and writes its state for the game display. |
| Reward test | [solana_reward_rehearsal.py](solana_reward_rehearsal.py) | Journals a signed test transfer, discards its submission acknowledgement and recovers it in a new process. |
| Windows game display | [native overlay](solana_overlay/) and [launcher](Play.ps1) | Draws wallet and purchase panels from local snapshots. The game, runtime and ScriptHook VI SDK must be supplied separately. |

For the optional overlay, configure CMake with `cmake -S solana_overlay -B build -DSHVI_SDK=<installed-sdk>`, then run `cmake --build build --config Release`. The Windows launcher expects the private game's `game/` and `runtime/` directories beside the script. Run `uv run --frozen pwsh -File ./Play.ps1 -ConnectWallet -RefreshWallet` for a wallet snapshot. A locally installed runtime and an unlocked save are needed to verify the native bank screen.

## Help build the next milestone

A real player's paired wallet still needs proof of control, and a funded reward still needs an independently verified game event. Two smaller contributions can be reproduced offline today: test recovery against an altered receipt, and improve the status shown when a submitted signature can't yet be found. [Contributor guide](CONTRIBUTING.md) · [Issue tracker](https://github.com/VicewireLabs/vicewire/issues)

## License

Vicewire-owned software is licensed under [Apache-2.0](LICENSE). The bundled Wallet Standard browser module retains its [upstream license](solana_pair/vendor/LICENSE). See [third-party notices](THIRD_PARTY.md) for scope.
