# Launch with pwsh -File Play.ps1. Use -Check for an offline title-loader check.
[CmdletBinding()]
param([switch]$Check, [string]$WalletAddress, [switch]$ConnectWallet, [switch]$RefreshWallet,
      [string]$OrderIntent, [string]$OrderDatabase)

$ErrorActionPreference = 'Stop'
$bridge = $PSScriptRoot
if ($ConnectWallet) {
    if ($Check -or $WalletAddress) { throw 'Use ConnectWallet by itself or with RefreshWallet and an optional order.' }
    if (($OrderIntent -and -not $OrderDatabase) -or ($OrderDatabase -and -not $OrderIntent)) {
        throw 'A purchase view requires both OrderIntent and OrderDatabase.'
    }
    $pairScript = Join-Path $bridge 'solana_pair.py'
    if ($OrderIntent) {
        $WalletAddress = & python -B $pairScript --intent $OrderIntent --database $OrderDatabase
    } else {
        $WalletAddress = & python -B $pairScript
    }
    if ($LASTEXITCODE -or -not $WalletAddress) { throw 'Wallet pairing did not return a public address.' }
}
$gameDir = Join-Path $PSScriptRoot 'game'
$gameExe = Join-Path $gameDir 'game_scarlett_master.exe'
$engine = Join-Path $PSScriptRoot 'runtime'
$env:VICTORY_GAME_DIR = $gameDir
$env:VICTORY_DATA_DIR = Join-Path $PSScriptRoot 'profile'
$env:VICTORY_CACHE_DIR = Join-Path $PSScriptRoot 'cache'
# If your installed runtime needs a Streamline SDK, set VICTORY_STREAMLINE_DIR before launching.
$playerLocalAppData = $env:LOCALAPPDATA
Remove-Item Env:VICTORY_CONFIG -ErrorAction SilentlyContinue

if ($RefreshWallet -and (-not $WalletAddress -or $Check)) {
    throw 'RefreshWallet requires WalletAddress and cannot run with Check.'
}
if (($OrderIntent -or $OrderDatabase) -and (-not $WalletAddress -or -not $OrderIntent -or -not $OrderDatabase -or $Check)) {
    throw 'A purchase view requires WalletAddress, OrderIntent and OrderDatabase.'
}
if ($Check) {
    Push-Location $engine
    try {
        $env:LOCALAPPDATA = Join-Path $engine 'appdata'
        & (Join-Path $engine 'target/release/victory.exe') run $gameExe --console series-x
        exit $LASTEXITCODE
    } finally {
        $env:LOCALAPPDATA = $playerLocalAppData
        Pop-Location
    }
}

$switches = @{
    VICTORY_TEXTURE_ROOM_PERCENT = '60'
    VICTORY_NO_WATCHDOG = '1'
}
if ($WalletAddress) {
    $env:BUCKME_WALLET_SNAPSHOT = Join-Path $PSScriptRoot 'wallet-view.txt'
    & python -B (Join-Path $bridge 'solana_watch.py') $WalletAddress --overlay-file $env:BUCKME_WALLET_SNAPSHOT
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    if ($OrderIntent) {
        $env:BUCKME_ORDER_SNAPSHOT = Join-Path $PSScriptRoot 'order-view.txt'
        Set-Content -LiteralPath $env:BUCKME_ORDER_SNAPSHOT -Value 'unavailable' -Encoding ascii
        $orderOptions = if ($RefreshWallet) { @('--refresh', '--wallet-file', $env:BUCKME_WALLET_SNAPSHOT) } else { @() }
        & python -B (Join-Path $bridge 'solana_order_view.py') --address $WalletAddress --intent $OrderIntent --database $OrderDatabase --out $env:BUCKME_ORDER_SNAPSHOT @orderOptions
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    } else {
        Remove-Item Env:BUCKME_ORDER_SNAPSHOT -ErrorAction SilentlyContinue
    }
    if ($RefreshWallet) { return }
    $switches['VICTORY_LOAD_DLLS'] = Join-Path $gameDir 'shvi/shvi_core.dll'
}
$watcher = $null
try {
    if ($OrderIntent) {
        $start = [Diagnostics.ProcessStartInfo]::new((Get-Command python -CommandType Application | Select-Object -First 1 -ExpandProperty Source))
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardInput = $true
        foreach ($argument in @('-B', (Join-Path $bridge 'solana_order_view.py'), '--address', $WalletAddress,
                                '--intent', $OrderIntent, '--database', (Resolve-Path -LiteralPath $OrderDatabase).Path,
                                '--out', $env:BUCKME_ORDER_SNAPSHOT, '--wallet-file', $env:BUCKME_WALLET_SNAPSHOT,
                                '--watch', '--error-log', (Join-Path $PSScriptRoot 'wallet-watch-errors.log'))) {
            $start.ArgumentList.Add($argument)
        }
        $watcher = [Diagnostics.Process]::Start($start)
        $watcherStart = $watcher.StartTime
    }
    $env:LOCALAPPDATA = Join-Path $engine 'appdata'
    & (Join-Path $engine 'scripts/play-VIctory_sm86.ps1') -Exe $gameExe -Dlss performance -More $switches
} finally {
    $env:LOCALAPPDATA = $playerLocalAppData
    if ($watcher) {
        try {
            $watcher.StandardInput.Close()
            if (-not $watcher.WaitForExit(3000) -and $watcher.StartTime -eq $watcherStart) {
                $watcher.Kill($true)
                $watcher.WaitForExit()
            }
        } finally {
            $watcher.Dispose()
        }
    }
}
