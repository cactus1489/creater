[CmdletBinding()]
param(
    [string]$ProjectRoot = 'C:\SunnyAIReels',
    [string]$PythonExecutable = 'C:\Python312\python.exe',
    [string]$PackagesRoot = 'C:\PythonPackages',
    [string]$ChromiumExecutable = 'C:\Chromium\chrome-win64\chrome.exe',
    [string]$SessionRoot = '',
    [string]$ProfileName = 'sunny',
    [switch]$OpenBlank,
    [switch]$SmokeTest,
    [switch]$PortTest,
    [switch]$ApproveBrowserLaunch
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$exitCode = 1
$savedEnvironment = @{}
$pushedLocation = $false

function Assert-NoPathRedirect([string]$Path) {
    $driveRoot = [IO.Path]::GetPathRoot($Path)
    $cursor = $driveRoot
    foreach ($part in $Path.Substring($driveRoot.Length).Split([char[]]'\/', [StringSplitOptions]::RemoveEmptyEntries)) {
        $cursor = [IO.Path]::Combine($cursor, $part)
        # Inspect each component before traversing it. A junction's target is
        # never used to validate the next component or to execute/import code.
        $item = Get-Item -LiteralPath $cursor -Force -ErrorAction SilentlyContinue
        if ($null -eq $item) { break }
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'SANDBOX_PATH_REDIRECT_DISABLED'
        }
    }
}

try {
    # This prevents accidental host use; the VM and read-only mappings provide
    # isolation. A username alone is not proof of a security boundary.
    if ($env:USERNAME -ne 'WDAGUtilityAccount') { throw 'SANDBOX_SESSION_REQUIRED' }
    if (($OpenBlank -and $SmokeTest) -or ($OpenBlank -and $PortTest) -or ($SmokeTest -and $PortTest)) { throw 'SESSION_MODE_CONFLICT' }
    if (($OpenBlank -or $SmokeTest -or $PortTest) -and -not $ApproveBrowserLaunch) { throw 'BROWSER_LAUNCH_APPROVAL_REQUIRED' }
    if ($ApproveBrowserLaunch -and -not ($OpenBlank -or $SmokeTest -or $PortTest)) { throw 'OPEN_BLANK_REQUIRED' }
    if ($SmokeTest -and $PSBoundParameters.ContainsKey('ProfileName')) { throw 'SMOKE_PROFILE_NAME_AUTOMATIC' }
    if ($PortTest -and $PSBoundParameters.ContainsKey('ProfileName')) { throw 'PORT_PROFILE_NAME_AUTOMATIC' }
    if (($SmokeTest -or $PortTest) -and @(Get-Process -Name chrome,chromium,msedge,firefox,headless_shell,chrome-headless-shell,MiniBrowser -ErrorAction SilentlyContinue).Count) {
        throw 'BROWSER_ALREADY_RUNNING'
    }
    if ([string]::IsNullOrEmpty($SessionRoot)) {
        $SessionRoot = [IO.Path]::Combine($env:LOCALAPPDATA, 'SunnyAIReels')
    }
    $paths = @{
        ProjectRoot = $ProjectRoot; PythonExecutable = $PythonExecutable
        PackagesRoot = $PackagesRoot; ChromiumExecutable = $ChromiumExecutable
        SessionRoot = $SessionRoot
    }
    # Validate ALL strings before ANY filesystem command, including Test-Path.
    foreach ($value in $paths.Values) {
        if ([string]::IsNullOrWhiteSpace($value) -or $value -notmatch '^[A-Za-z]:[\\/]' -or $value.Substring(2).Contains(':') -or $value -match '(^|[\\/])\.\.?([\\/]|$)') {
            throw 'SANDBOX_LOCAL_PATH_REQUIRED'
        }
    }
    foreach ($value in $paths.Values) {
        if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($value)).DriveType -eq [IO.DriveType]::Network) {
            throw 'SANDBOX_LOCAL_PATH_REQUIRED'
        }
        Assert-NoPathRedirect ([IO.Path]::GetFullPath($value))
    }
    if (-not (Test-Path -LiteralPath $PythonExecutable -PathType Leaf)) { throw 'PYTHON_EXECUTABLE_INVALID' }
    if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot 'app\flow\browser_session.py') -PathType Leaf)) { throw 'SANDBOX_PROJECT_INVALID' }
    if (-not (Test-Path -LiteralPath $ChromiumExecutable -PathType Leaf)) { throw 'CHROMIUM_EXECUTABLE_INVALID' }
    $nodeExecutable = Join-Path $PackagesRoot 'playwright\driver\node.exe'
    if (-not (Test-Path -LiteralPath $nodeExecutable -PathType Leaf)) { throw 'PLAYWRIGHT_NODE_INVALID' }

    # Changes are process-local and restored on return. No directories are
    # created by prepare, and bytecode cannot be written into shared sources.
    $environment = @{
        PYTHONPATH = $ProjectRoot + [IO.Path]::PathSeparator + $PackagesRoot
        PYTHONHOME = $null
        PYTHONDONTWRITEBYTECODE = '1'
        PYTHONPYCACHEPREFIX = Join-Path $SessionRoot 'temp\pycache'
        PYTHONNOUSERSITE = '1'
        PYTHONSAFEPATH = '1'
        PYTHONUTF8 = '1'
        PLAYWRIGHT_NODEJS_PATH = $nodeExecutable
        PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = '1'
        SUNNY_SESSION_ROOT = $SessionRoot
        SUNNY_CHROMIUM_EXECUTABLE = $ChromiumExecutable
        TEMP = Join-Path $SessionRoot 'temp'
        TMP = Join-Path $SessionRoot 'temp'
        TMPDIR = Join-Path $SessionRoot 'temp'
    }
    foreach ($name in $environment.Keys) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $environment[$name], 'Process')
    }
    Push-Location -LiteralPath $ProjectRoot
    $pushedLocation = $true
    $probe = @'
import sys
from pathlib import Path
try:
    if sys.version_info < (3, 12):
        raise RuntimeError()
    import greenlet
    import playwright
    from playwright.sync_api import sync_playwright
    from app.flow import browser_session
    packages = Path(sys.argv[2]).resolve()
    if not all(Path(package.__file__).resolve().is_relative_to(packages) for package in (playwright, greenlet)):
        raise RuntimeError()
    expected_module = Path(sys.argv[3]) / 'app' / 'flow' / 'browser_session.py'
    if Path(browser_session.__file__).resolve() != expected_module.resolve():
        raise RuntimeError()
    config = browser_session.SessionConfig.from_environment(sys.argv[1])
    if sys.pycache_prefix != str(config.temporary_path / 'pycache'):
        raise RuntimeError()
except Exception:
    sys.exit(3)
'@
    & $PythonExecutable -B -s -P -c $probe $ProfileName $PackagesRoot $ProjectRoot
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        Write-Output 'SANDBOX_IMPORT_CHECK_FAILED'
    } else {
        if ($PortTest) {
            $sessionArguments = @('-B', '-s', '-P', '-m', 'app.flow.sandbox_port_check', '--port-test', '--approve-browser-launch')
        } elseif ($SmokeTest) {
            $sessionArguments = @('-B', '-s', '-P', '-m', 'app.flow.sandbox_smoke', '--smoke-test', '--approve-browser-launch')
        } else {
            $sessionArguments = @('-B', '-s', '-P', '-m', 'app.flow.browser_session')
            if ($OpenBlank) {
                $sessionArguments += @('open-blank', '--approve-browser-launch')
            } else {
                $sessionArguments += 'prepare'
            }
            $sessionArguments += @('--profile-name', $ProfileName)
        }
        & $PythonExecutable @sessionArguments
        $exitCode = $LASTEXITCODE
    }
} catch {
    $knownCodes = @('SANDBOX_SESSION_REQUIRED', 'BROWSER_LAUNCH_APPROVAL_REQUIRED',
        'OPEN_BLANK_REQUIRED', 'PYTHON_EXECUTABLE_INVALID', 'SANDBOX_PROJECT_INVALID',
        'CHROMIUM_EXECUTABLE_INVALID', 'PLAYWRIGHT_NODE_INVALID',
        'SANDBOX_LOCAL_PATH_REQUIRED', 'SANDBOX_PATH_REDIRECT_DISABLED',
        'SESSION_MODE_CONFLICT', 'SMOKE_PROFILE_NAME_AUTOMATIC', 'PORT_PROFILE_NAME_AUTOMATIC', 'BROWSER_ALREADY_RUNNING')
    $message = $_.Exception.Message
    if ($message -in $knownCodes) { Write-Output $message }
    else { Write-Output 'SANDBOX_LAUNCHER_FAILED' }
    $exitCode = 1
} finally {
    if ($pushedLocation) { Pop-Location }
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
}
exit $exitCode
