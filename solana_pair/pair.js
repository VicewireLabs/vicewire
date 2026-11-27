import { getWallets } from "/wallets.js";

const registry = getWallets();
const chain = "solana:devnet";
const preview = document.documentElement.dataset.mode === "preview";
const hasPurchase = document.documentElement.dataset.purchase === "true";
const storageKey = "story-mode-pair";
const fragment = location.hash.slice(1);
let token = "";
let expiresAt = 0;
if (!preview) {
  try {
    if (fragment) sessionStorage.setItem(storageKey, JSON.stringify({ token: fragment, until: Date.now() + 180000 }));
    const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (saved?.until > Date.now()) { token = saved.token; expiresAt = saved.until; }
    else sessionStorage.removeItem(storageKey);
  } catch {
    token = fragment;
    expiresAt = Date.now() + 180000;
  }
}
function forgetSession() {
  token = "";
  try { sessionStorage.removeItem(storageKey); } catch { /* Storage may be disabled. */ }
}
const launchCommand = "uv run --frozen pwsh -File ./Play.ps1 -ConnectWallet -RefreshWallet";
history.replaceState(null, "", "/");
const byId = id => document.getElementById(id);
const action = byId("action");
const status = byId("status");
const walletList = byId("wallet");
const accountList = byId("account");
if (hasPurchase) {
  byId("title").textContent = "Review your purchase";
  byId("description").textContent = "Connect the account used for this purchase to check the amounts and follow its receipt.";
  byId("panel-title").textContent = "Purchase panel";
  byId("panel-access").textContent = "View receipt";
  byId("hotkey").textContent = "F7";
}
let candidates = [];
let selectedWallet;
let busy = false;
let paired = false;
let expired = false;
let unsubscribe;
let needsSelection = false;
let previousAddresses;
let reviewed;
let accountRevision = 0;

function sol(lamports) {
  const value = BigInt(lamports);
  const fraction = (value % 1000000000n).toString().padStart(9, "0").replace(/0+$/, "");
  return (value / 1000000000n).toString() + (fraction ? "." + fraction : "") + " SOL";
}

function displayPurchase(sheet) {
  byId("purchase").hidden = !sheet;
  if (!sheet) return;
  byId("purchase-item").textContent = sheet.item;
  byId("merchant-address").textContent = sheet.merchant;
  byId("fee-address").textContent = sheet.fee_recipient;
  byId("price").textContent = sol(sheet.price);
  byId("service-fee").textContent = sol(sheet.service_fee);
  byId("network-fee").textContent = sol(sheet.network_fee);
  byId("total").textContent = sol(sheet.total);
  byId("receipt-state").textContent = {
    credited: "Paid at finalized slot " + sheet.slot, failed: "Failed at finalized slot " + sheet.slot,
    pending: "Awaiting finality", "manual review": "Under review", "awaiting wallet": "Awaiting wallet",
    "expired awaiting reconciliation": "Quote expired"
  }[sheet.state];
}

function accounts(wallet) {
  return wallet.accounts.filter(account => account.chains.includes(chain));
}

function setOptions(select, values) {
  const previous = select.value;
  select.replaceChildren(...values.map(([value, label]) => new Option(label, value)));
  if (values.some(([value]) => value === previous)) select.value = previous;
}

function render(note) {
  if (paired) return;
  if (!token) {
    displayPurchase(null);
    byId("session-label").textContent = preview ? "Launcher preview" : "Pairing ended";
    byId("wallet-picker").hidden = true;
    byId("account-picker").hidden = true;
    byId("change-wallet").hidden = true;
    action.disabled = false;
    action.textContent = "Copy pairing command";
    status.textContent = note || (preview ? "Run the command in PowerShell to pair your wallet and check its balance before launching the game."
      : "This pairing session ended. Start a new one from PowerShell.");
    return;
  }
  const oldWallet = candidates[Number(walletList.value)];
  candidates = registry.get().filter(wallet => wallet.chains.includes(chain) && wallet.features["standard:connect"]);
  if (selectedWallet && !candidates.includes(selectedWallet)) clearSelection();
  setOptions(walletList, candidates.map((wallet, i) => [String(i), wallet.name]));
  if (oldWallet && candidates.includes(oldWallet)) walletList.value = String(candidates.indexOf(oldWallet));
  const available = selectedWallet ? accounts(selectedWallet) : [];
  const currentAddresses = available.map(account => account.address).sort().join(",");
  if (selectedWallet && previousAddresses !== undefined && currentAddresses !== previousAddresses) {
    accountRevision++;
    reviewed = undefined;
    needsSelection = true;
    accountList.value = "";
  }
  previousAddresses = selectedWallet ? currentAddresses : undefined;
  const options = available.map((account, i) => [account.address,
    "Account " + (i + 1) + " · " + account.address.slice(0, 5) + "…" + account.address.slice(-5)]);
  if (needsSelection) options.unshift(["", "Choose a public address"]);
  setOptions(accountList, options);
  byId("selected-address").textContent = accountList.value;
  if (reviewed?.payer !== accountList.value) reviewed = undefined;
  displayPurchase(reviewed);
  byId("wallet-picker").hidden = !candidates.length || !!selectedWallet;
  byId("account-picker").hidden = !selectedWallet || !available.length;
  action.disabled = busy || expired || !candidates.length || (!!selectedWallet && !accountList.value);
  byId("change-wallet").hidden = !selectedWallet;
  byId("change-wallet").disabled = busy;
  walletList.disabled = busy;
  accountList.disabled = busy;
  action.textContent = busy ? "Waiting…" : !selectedWallet ? "Connect wallet"
    : !hasPurchase ? "Use this address" : reviewed ? "Watch this purchase" : "Review purchase";
  action.setAttribute("aria-busy", String(busy));
  status.textContent = note || (expired ? "Pairing expired. Restart wallet pairing from the game launcher."
    : !candidates.length ? "Open a Solana wallet extension that supports Devnet in this browser."
    : selectedWallet && !available.length ? "Allow a Devnet account in your wallet, or choose another wallet."
    : needsSelection ? "Your wallet’s accounts changed. Choose the public address again."
    : reviewed ? "The game checks for a finalized payment and records its receipt. Watching requests no signature."
    : selectedWallet ? "Confirm the public address to use in the game." : "Your wallet will ask to share its public address.");
}

function clearSelection() {
  if (unsubscribe) unsubscribe();
  unsubscribe = undefined;
  selectedWallet = undefined;
  needsSelection = false;
  previousAddresses = undefined;
  accountRevision++;
  reviewed = undefined;
}

action.addEventListener("click", async () => {
  if (action.disabled) return;
  if (!token) {
    try {
      await navigator.clipboard.writeText(launchCommand);
      render("Copied. Run the command in PowerShell to start wallet pairing.");
    } catch {
      byId("launch-command").textContent = launchCommand;
      byId("launch-command").hidden = false;
      render("Copy this command and run it in PowerShell.");
    }
    return;
  }
  busy = true;
  let note;
  const chosen = selectedWallet || candidates[Number(walletList.value)];
  const address = accountList.value;
  const revision = accountRevision;
  render();
  try {
    if (!selectedWallet) {
      await chosen.features["standard:connect"].connect();
      if (!registry.get().includes(chosen)) throw new Error("disconnected");
      selectedWallet = chosen;
      unsubscribe = chosen.features["standard:events"]?.on("change", () => render());
    } else {
      if (!address || needsSelection || !accounts(chosen).some(account => account.address === address)) throw new Error("disconnected");
      const requestingReview = hasPurchase && !reviewed;
      const response = await fetch(requestingReview ? "/review" : "/pair", {
        method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify({ address, chain })
      });
      if (response.status === 410 || response.status === 403) { forgetSession(); expired = true; }
      if (response.status === 422) { reviewed = undefined; note = "Choose the wallet account used for this purchase."; return; }
      if (response.status === 409) { reviewed = undefined; note = "The purchase changed. Review the latest details."; return; }
      if (!response.ok) throw new Error("session");
      if (requestingReview) {
        const sheet = await response.json();
        if (revision !== accountRevision || chosen !== selectedWallet || address !== accountList.value || sheet.payer !== address) {
          note = "The wallet account changed. Review the purchase again.";
          return;
        }
        reviewed = sheet;
        return;
      }
      paired = true;
      forgetSession();
      clearSelection();
      byId("wallet-picker").hidden = true;
      byId("account-picker").hidden = true;
      byId("change-wallet").hidden = true;
      byId("linked").textContent = address;
      byId("linked").hidden = false;
      action.textContent = hasPurchase ? "Purchase linked" : "Address paired";
      action.disabled = true;
      action.setAttribute("aria-busy", "false");
      status.textContent = "The game launcher is reading your finalized Devnet balance. You can close this tab.";
    }
  } catch {
    note = selectedWallet ? "The address could not be paired. Check the selected account and restart pairing if the session has expired."
      : "Connection was closed. Choose a wallet and try again.";
  } finally {
    busy = false;
    render(note);
  }
});

registry.on("register", () => render());
registry.on("unregister", () => render());
accountList.addEventListener("change", () => {
  accountRevision++;
  reviewed = undefined;
  if (accountList.value) needsSelection = false;
  render();
});
byId("change-wallet").addEventListener("click", () => { clearSelection(); render(); });
if (token) setTimeout(() => { expired = true; forgetSession(); render(); }, Math.max(0, expiresAt - Date.now()));
render();
