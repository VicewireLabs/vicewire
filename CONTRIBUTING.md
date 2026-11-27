# Contributing

Start with the quickstart in the [README](README.md). A normal test run needs neither a game install nor money. Open a pull request against `main` with the behavior you changed, the command you ran, and the result. The Windows and Linux test jobs run on pull requests.

## Two places to start

**Test read-only reward recovery.** In [test_solana_reward_rehearsal.py](test_solana_reward_rehearsal.py), build a small fake RPC response for the recorded reward. Cover a matching finalized receipt, different signed bytes, and incorrect player or treasury deltas. Verify that opening a missing journal in recovery mode leaves the filesystem unchanged. All cases should run offline. [Discuss this task](https://github.com/VicewireLabs/vicewire/issues/new?title=Test+read-only+reward+recovery)

**Make pending checkout states easier to diagnose.** Exercise a known pending signature before and after its blockhash validity window with a fake RPC. Specify what evidence the UI needs before it can report an expired order. Cover an RPC timeout and a lagging response. A lookup returning no result must not cause a replacement payment to be signed or submitted. [Discuss this task](https://github.com/VicewireLabs/vicewire/issues/new?title=Clarify+pending+checkout+status)

For larger changes, open an issue first with the player scenario and expected behavior. Keep watch-only pairing, player authorization and treasury signing distinct. Use generated identities and test funds for financial flows. Screenshots and issue reports should omit private keys, session tokens and machine-specific paths.

Contributions of code to this repository are under Apache-2.0. Preserve license notices when changing third-party code.
