# Launch the installed Windows Store Codex with a process-local HTTP proxy.
param(
    [Parameter(Mandatory = $true)]
    [ValidateRange(1, 65535)]
    [int]$ProxyPort,
    [switch]$ShowErrorDialog
)

function Get-StoreDesktopProcesses($ProcessName, $Image) {
    Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Where-Object {
        $path = $_.Path
        if (!$path -and !$_.HasExited) { throw 'Cannot verify the path of a running Codex desktop process.' }
        $path -eq $Image
    }
}

$ErrorActionPreference = 'Stop'
$lock = [Threading.Mutex]::new($false, 'Local\ClashCodexOptimizerWindowsStore')
$owned = $false
try {
    try { $owned = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { throw 'Another Codex Store launch is in progress.' }

    $package = Get-AppxPackage OpenAI.Codex | Select-Object -First 1
    if (-not $package) { throw 'The Microsoft Store Codex app is not installed.' }
    $app = (Get-AppxPackageManifest $package).Package.Applications.Application |
        Where-Object Id -eq 'App' | Select-Object -First 1
    if (-not $app.Executable) { throw 'The Store desktop entry was not found in the package manifest.' }
    $image = [IO.Path]::GetFullPath((Join-Path $package.InstallLocation $app.Executable))
    $processName = [IO.Path]::GetFileNameWithoutExtension($image)
    $alias = (Get-Command chatgpt-desktop.exe -CommandType Application).Source

    $runningMessage = 'A Codex desktop process is still running. Quit Codex from the app or tray, wait for exit, then try again.'
    $instances = @(Get-StoreDesktopProcesses $processName $image)
    if ($instances.Count) {
        Wait-Process -InputObject $instances -Timeout 15 -ErrorAction SilentlyContinue
    }
    if (@(Get-StoreDesktopProcesses $processName $image).Count) { throw $runningMessage }

    $tcp = [Net.Sockets.TcpClient]::new()
    try {
        $connection = $tcp.ConnectAsync('127.0.0.1', $ProxyPort)
        if (-not $connection.Wait(1500) -or -not $tcp.Connected) { throw 'Proxy unavailable.' }
    } catch {
        throw "Clash is not listening on 127.0.0.1:$ProxyPort. Start Clash or verify its HTTP/mixed port."
    } finally { $tcp.Dispose() }

    $proxy = "http://127.0.0.1:$ProxyPort"
    $child = @{ HTTP_PROXY = $proxy; HTTPS_PROXY = $proxy; ALL_PROXY = $proxy; NO_PROXY = 'localhost,127.0.0.1,::1' }
    $previous = @{}
    foreach ($key in $child.Keys) { $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process') }
    try {
        foreach ($key in $child.Keys) { [Environment]::SetEnvironmentVariable($key, $child[$key], 'Process') }
        if (@(Get-StoreDesktopProcesses $processName $image).Count) { throw $runningMessage }
        $launched = Start-Process -FilePath $alias -ArgumentList "--proxy-server=$proxy" -PassThru
    } finally {
        foreach ($key in $child.Keys) { [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process') }
    }

    $deadline = (Get-Date).AddSeconds(10)
    while ($launched -and !$launched.HasExited -and (Get-Date) -lt $deadline) {
        $started = Get-StoreDesktopProcesses $processName $image | Where-Object Id -eq $launched.Id
        if ($started -and !$launched.HasExited) {
            Write-Output "Codex Store: new desktop process observed (PID $($launched.Id))."
            return
        }
        Start-Sleep -Milliseconds 300
    }
    throw 'New Codex desktop process could not be verified. Check the app before trying again.'
} catch {
    if ($ShowErrorDialog) {
        Add-Type -AssemblyName System.Windows.Forms
        [void][Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Codex Desktop', 'OK', 'Warning')
    }
    throw
} finally {
    if ($owned) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
