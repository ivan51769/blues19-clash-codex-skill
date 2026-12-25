import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest


ASSET = (Path(__file__).resolve().parents[1] / 'skills' / 'clash-codex-optimizer'
         / 'assets' / 'start-windows-store-codex.ps1')
POWERSHELL = shutil.which('powershell.exe') if os.name == 'nt' else None
WRAPPER = r'''
param([int]$Port, [string]$Scenario)
$ErrorActionPreference = 'Stop'
function Get-AppxPackage($Name) {
    if ($Name -ne 'OpenAI.Codex') { throw 'Unexpected package lookup' }
    [pscustomobject]@{InstallLocation = $PSScriptRoot}
}
function Get-AppxPackageManifest($Package) {
    [xml]'<Package><Applications><Application Id="App" Executable="app/ChatGPT.exe" /></Applications></Package>'
}
function Get-Command($Name, $CommandType) {
    if ($Name -ne 'chatgpt-desktop.exe' -or $CommandType -ne 'Application') { throw 'Unexpected alias lookup' }
    [pscustomobject]@{Source = 'synthetic-alias.exe'}
}
function Get-Process($Name, $ErrorAction) {
    if ($Name -ne 'ChatGPT') { throw 'Unexpected process lookup' }
    $image = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'app/ChatGPT.exe'))
    if (($Scenario -eq 'tray' -or $Scenario -eq 'exits') -and !$global:oldExited) {
        [pscustomobject]@{ Path = $image; Id = 1100; MainWindowTitle = ''; MainWindowHandle = 0
            Responding = $true; StartTime = (Get-Date).AddMinutes(-1) }
    }
    if ($global:spawned) {
        [pscustomobject]@{ Path = $image; Id = 2200 }
    }
    $global:lookups++
    if ($Scenario -eq 'competing' -and $global:lookups -ge 3) {
        [pscustomobject]@{ Path = $image; Id = 3300 }
    }
}
function Wait-Process($InputObject, $Timeout, $ErrorAction) {
    if ($InputObject.Id -ne 1100 -or $Timeout -ne 15) { throw 'Wrong process waited on' }
    if ($Scenario -eq 'exits') { $global:oldExited = $true }
}
function Get-Date {
    $global:clock = $global:clock.AddSeconds(1)
    $global:clock
}
function Start-Sleep($Milliseconds) {}
function Start-Process($FilePath, $ArgumentList, [switch]$PassThru) {
    if ($Scenario -in 'closed-port', 'tray', 'competing') { throw 'Launcher tried to start when it should stop' }
    $proxy = "http://127.0.0.1:$Port"
    if ($FilePath -ne 'synthetic-alias.exe' -or $ArgumentList -ne "--proxy-server=$proxy" -or
        $env:HTTP_PROXY -ne $proxy -or $env:HTTPS_PROXY -ne $proxy -or
        $env:ALL_PROXY -ne $proxy -or $env:NO_PROXY -ne 'localhost,127.0.0.1,::1') {
        throw 'Incorrect child launch configuration'
    }
    'mock-launch-called' | Write-Host
    if ($Scenario -ne 'handoff') { $global:spawned = $true }
    if ($PassThru) { [pscustomobject]@{ Id = 2200; HasExited = ($Scenario -eq 'handoff') } }
}
$global:clock = [datetime]::new(2025, 1, 1)
$global:lookups = 0
$global:oldExited = $false
$global:spawned = $false
$expectedError = @{
    'closed-port' = '*not listening*'
    tray = '*desktop process is still running*'
    competing = '*desktop process is still running*'
    handoff = '*New Codex desktop process could not be verified*'
}[$Scenario]
$env:HTTP_PROXY = 'original'
Remove-Item Env:ALL_PROXY -ErrorAction SilentlyContinue
try { & "$PSScriptRoot/start-windows-store-codex.ps1" -ProxyPort $Port }
catch {
    if (!$expectedError -or $_.Exception.Message -notlike $expectedError) { throw }
    'launch-unverified-or-refused'
}
if ($env:HTTP_PROXY -ne 'original' -or (Test-Path Env:ALL_PROXY)) { throw 'Proxy leaked into caller' }
'env-restored'
'''


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required for the Windows Store launcher')
class WindowsStoreLauncherTests(unittest.TestCase):
    def launch(self, scenario='cold'):
        with socket.socket() as loopback, tempfile.TemporaryDirectory() as temp:
            loopback.bind(('127.0.0.1', 0))
            if scenario != 'closed-port':
                loopback.listen(1)
            root = Path(temp)
            (root / ASSET.name).write_bytes(ASSET.read_bytes())
            wrapper = root / 'verify.ps1'
            wrapper.write_text(WRAPPER, encoding='ascii')
            cmd = [POWERSHELL, '-NoProfile', '-NonInteractive', '-File', str(wrapper),
                   '-Port', str(loopback.getsockname()[1]), '-Scenario', scenario]
            result = subprocess.run(cmd, cwd=root, capture_output=True, text=True, errors='replace', timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('env-restored', result.stdout)
        return result.stdout

    def test_launch_with_explicit_loopback_proxy_and_restore_caller_environment(self):
        output = self.launch()
        self.assertIn('mock-launch-called', output)
        self.assertIn('new desktop process observed', output)

    def test_closed_port_does_not_launch(self):
        self.assertIn('launch-unverified-or-refused', self.launch('closed-port'))

    def test_tray_instance_is_not_reactivated_or_relaunched(self):
        output = self.launch('tray')
        self.assertIn('launch-unverified-or-refused', output)
        self.assertNotIn('mock-launch-called', output)

    def test_waits_for_old_process_to_exit_before_starting(self):
        self.assertIn('new desktop process observed', self.launch('exits'))

    def test_competing_desktop_before_launch_is_refused(self):
        self.assertIn('launch-unverified-or-refused', self.launch('competing'))

    def test_alias_handoff_cannot_claim_a_verified_new_process(self):
        output = self.launch('handoff')
        self.assertIn('mock-launch-called', output)
        self.assertIn('launch-unverified-or-refused', output)
        self.assertNotIn('new desktop process observed', output)
