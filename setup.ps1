<#
.SYNOPSIS
    Set up Job Finder on Windows (on macOS or Linux, use setup.sh).

.DESCRIPTION
    Checks what's installed, installs only what's missing or too old, then
    installs the project's dependencies. Safe to run again: anything already
    set up is left as it is.

    What the project needs, and what's installed when it's missing or too old:

      Python 3.11+     The backend's locked packages need it. If none is found:
                       pyenv-win (when it isn't installed), then Python 3.12 with
                       it. Your default python isn't changed.
      pipenv           Installed with pipx (pipx itself is installed with pip if needed).
      Node.js 22.13+   On an LTS line (22, 24, 26, ...); npm comes with it. If it's
                       missing or too old: nvm-windows (with winget), then the
                       current LTS with it.

    Then: pipenv install --dev in backend\ and npm install in frontend\.

.PARAMETER DryRun
    Only show what it finds and what it would do.

.PARAMETER Yes
    Don't ask before installing anything.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1 -DryRun
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'

$MinPython = [version]'3.11'
# What pyenv-win installs: the newest 3.12 with a Windows installer (pyenv-win
# uses python.org's installers; later 3.12 releases are source-only). The
# Pipfile.lock was resolved on 3.12.
$PyenvPython = '3.12.10'
$MinNode = [version]'22.13'   # on an even (LTS) major; see Test-NodeVersion
$PyenvWinInstaller = 'https://raw.githubusercontent.com/pyenv-win/pyenv-win/master/pyenv-win/install-pyenv-win.ps1'
$NvmWingetId = 'CoreyButler.NVMforWindows'
$Root = $PSScriptRoot

if ($PSVersionTable.PSEdition -eq 'Core' -and -not $IsWindows) {
    Write-Host 'setup.ps1 is for Windows; on macOS or Linux run ./setup.sh instead.'
    exit 1
}

# --- Output and running commands -------------------------------------------------------

function Say([string]$Text) { Write-Host $Text }
function Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" }
function Fail([string]$Text) {
    Write-Host ''
    Write-Host "setup.ps1: $Text" -ForegroundColor Red
    exit 1
}

function Format-CommandLine([string]$Command, [string[]]$Arguments) {
    $parts = @($Command) + @($Arguments) | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
    return ($parts -join ' ')
}

# Run a program and return what it printed (its lines), or $null if it's
# missing or fails. Never throws: Windows PowerShell turns a program's stderr
# into errors when $ErrorActionPreference is Stop.
function Get-Output([string]$Command, [string[]]$Arguments = @()) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Command @Arguments 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return $output
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $previous
    }
}

# Whether a program runs and exits with 0 (its output is thrown away).
function Test-Succeeds([string]$Command, [string[]]$Arguments = @()) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Command @Arguments 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $previous
    }
}

# Show a command, then run it (with -DryRun, only show it). Stops the script if
# it fails, unless its exit code is one of $AllowedExitCodes.
function Invoke-Logged([string]$Command, [string[]]$Arguments = @(), [int[]]$AllowedExitCodes = @(0)) {
    Write-Host ('  > ' + (Format-CommandLine $Command $Arguments))
    if ($DryRun) { return }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Command @Arguments | Out-Host
        $code = $LASTEXITCODE
    } catch {
        Fail "couldn't run ${Command}: $($_.Exception.Message)"
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($AllowedExitCodes -notcontains $code) { Fail "that failed (exit code $code); see above." }
}

function Test-Command([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

# Pick up PATH and other variables an installer just set for new windows.
function Update-SessionEnvironment {
    foreach ($name in 'NVM_HOME', 'NVM_SYMLINK', 'PYENV', 'PYENV_ROOT', 'PYENV_HOME') {
        $value = [Environment]::GetEnvironmentVariable($name, 'User')
        if (-not $value) { $value = [Environment]::GetEnvironmentVariable($name, 'Machine') }
        if ($value) { Set-Item -Path "env:$name" -Value $value }
    }
    $current = $env:Path -split ';'
    $saved = ([Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
        [Environment]::GetEnvironmentVariable('Path', 'User')) -split ';'
    foreach ($entry in $saved) {
        if ($entry -and $current -notcontains $entry) { $env:Path = "$env:Path;$entry" }
    }
}

# --- Python ----------------------------------------------------------------------------

# Prints a Python's version and the interpreter itself (outside any virtualenv
# it belongs to). Single quotes only: Windows PowerShell drops double quotes
# from arguments to programs.
$Probe = "import sys; print('%d.%d.%d' % tuple(sys.version_info[:3])); " +
    "print(getattr(sys, '_base_executable', '') or sys.executable)"

$script:Py = $null
$script:PyVersion = $null
$script:OldPython = $null

function Test-Python([string]$Command, [string[]]$Prefix = @(), [string]$Label) {
    $lines = @(Get-Output $Command (@($Prefix) + @('-c', $Probe)))
    if ($lines.Count -lt 2 -or -not $lines[0]) { return $false }
    $version = $null
    if (-not [version]::TryParse(([string]$lines[0]).Trim(), [ref]$version)) { return $false }
    if ($version -ge $MinPython) {
        $script:Py = ([string]$lines[1]).Trim()
        $script:PyVersion = $version.ToString()
        return $true
    }
    if (-not $script:OldPython) { $script:OldPython = "$version ($Label)" }
    return $false
}

$PyenvHome = Join-Path $env:USERPROFILE '.pyenv\pyenv-win'

function Find-Pyenv {
    $command = Get-Command pyenv -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $bat = Join-Path $PyenvHome 'bin\pyenv.bat'
    if (Test-Path $bat) { return $bat }
    return $null
}

function Find-Python {
    # Your default first (the Microsoft Store's "python" placeholder fails the
    # probe), then the versions the lock was tested with.
    if (Test-Command python) {
        if (Test-Python 'python' @() 'python') { return $true }
    }
    if (Test-Command py) {
        foreach ($version in '3.12', '3.13', '3.11', '3.14') {
            if (Test-Python 'py' @("-$version") "py -$version") { return $true }
        }
    }
    # One pyenv-win installed earlier (maybe by this script).
    $versions = Join-Path $PyenvHome 'versions'
    if (Test-Path $versions) {
        foreach ($dir in Get-ChildItem $versions -Directory -Filter '3.*') {
            $exe = Join-Path $dir.FullName 'python.exe'
            if ((Test-Path $exe) -and (Test-Python $exe @() $exe)) { return $true }
        }
    }
    return $false
}

# --- pipenv ----------------------------------------------------------------------------

$script:Pipenv = $null

function Find-Pipenv {
    $candidates = @()
    $command = Get-Command pipenv -ErrorAction SilentlyContinue
    if ($command) { $candidates += $command.Source }
    $candidates += Join-Path $env:USERPROFILE '.local\bin\pipenv.exe'
    foreach ($candidate in $candidates) {
        if ((Test-Path $candidate) -and (Get-Output $candidate @('--version'))) {
            $script:Pipenv = $candidate
            return $true
        }
    }
    return $false
}

# --- Node.js ---------------------------------------------------------------------------

$script:NodeVersion = $null

# Whether Node.js $Text (e.g. v22.14.0) will do: at least $MinNode, on an even major.
function Test-NodeVersion([string]$Text) {
    $version = $null
    if (-not [version]::TryParse($Text.Trim().TrimStart('v'), [ref]$version)) { return $false }
    return (($version.Major % 2) -eq 0) -and ($version -ge $MinNode)
}

function Find-Node {
    $script:NodeVersion = $null
    $output = Get-Output 'node' @('--version')
    if (-not $output) { return $false }
    $script:NodeVersion = ([string]@($output)[0]).Trim()
    return (Test-NodeVersion $script:NodeVersion) -and [bool](Get-Output 'npm' @('--version'))
}

function Find-Nvm {
    $command = Get-Command nvm -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $homes = @($env:NVM_HOME,
        [Environment]::GetEnvironmentVariable('NVM_HOME', 'User'),
        [Environment]::GetEnvironmentVariable('NVM_HOME', 'Machine'),
        (Join-Path $env:LOCALAPPDATA 'nvm'),
        (Join-Path $env:APPDATA 'nvm'))
    foreach ($dir in $homes) {
        if ($dir -and (Test-Path (Join-Path $dir 'nvm.exe'))) { return (Join-Path $dir 'nvm.exe') }
    }
    return $null
}

# --- What's here, and the plan ---------------------------------------------------------

Say "Job Finder setup: Windows ($env:PROCESSOR_ARCHITECTURE), PowerShell $($PSVersionTable.PSVersion)"
Say ''

$needPython = $false; $needPyenv = $false; $needPipenv = $false; $needNode = $false; $needNvm = $false
$pyenv = Find-Pyenv
$nvm = Find-Nvm

if (Find-Python) {
    Say "  Python $MinPython+     found $($script:PyVersion) ($($script:Py))"
} else {
    $needPython = $true
    if ($script:OldPython) { $found = "found $($script:OldPython), too old" } else { $found = 'not found' }
    if ($pyenv) {
        Say "  Python $MinPython+     $found -> install Python $PyenvPython with pyenv-win ($pyenv)"
    } else {
        $needPyenv = $true
        Say "  Python $MinPython+     $found -> install pyenv-win, then Python $PyenvPython with it"
    }
}

if (Find-Pipenv) {
    Say "  pipenv          found ($($script:Pipenv))"
} else {
    $needPipenv = $true
    Say '  pipenv          not found -> install it with pipx'
}

if (Find-Node) {
    Say "  Node.js $MinNode+  found $($script:NodeVersion), npm $(Get-Output 'npm' @('--version'))"
} else {
    $needNode = $true
    if ($script:NodeVersion -and -not (Test-NodeVersion $script:NodeVersion)) {
        $found = "found $($script:NodeVersion), which won't do"
    } elseif ($script:NodeVersion) {
        $found = "found $($script:NodeVersion) without npm"
    } else {
        $found = 'not found'
    }
    if ($nvm) {
        Say "  Node.js $MinNode+  $found -> install the current LTS with nvm-windows"
    } else {
        $needNvm = $true
        Say "  Node.js $MinNode+  $found -> install nvm-windows (with winget), then the current LTS with it"
    }
}
Say '  Then            pipenv install --dev (backend\), npm install (frontend\)'

if ($DryRun) {
    Say ''
    Say 'Dry run: these are the commands it would run.'
} elseif (($needPython -or $needPipenv -or $needNode) -and -not $Yes) {
    if ([Console]::IsInputRedirected) {
        Fail 'some tools need installing (above). Run it in a terminal to confirm, or pass -Yes.'
    }
    $answer = Read-Host "`nInstall what is missing? [Y/n]"
    if ($answer -and $answer -notmatch '^[Yy]') { Say 'Nothing was changed.'; exit 0 }
}

# --- Installing --------------------------------------------------------------------------

$newWindow = $false   # something was added to PATH for new windows

if ($needPython) {
    if ($needPyenv) {
        Step 'pyenv-win'
        $installer = Join-Path $env:TEMP 'install-pyenv-win.ps1'
        Say "  > Invoke-WebRequest -UseBasicParsing -Uri $PyenvWinInstaller -OutFile $installer"
        Say "  > & $installer"
        if (-not $DryRun) {
            [Net.ServicePointManager]::SecurityProtocol =
                [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri $PyenvWinInstaller -OutFile $installer
            & $installer
            Update-SessionEnvironment
        }
        $pyenv = Join-Path $PyenvHome 'bin\pyenv.bat'
        $newWindow = $true
    }
    Step "Python $PyenvPython"
    # A pyenv-win older than this Python needs its list of versions updated first.
    $known = @(Get-Output $pyenv @('install', '--list')) | Where-Object { $_ } | ForEach-Object { "$_".Trim() }
    if (-not $DryRun -and -not (@($known) -contains $PyenvPython)) {
        Invoke-Logged $pyenv @('update')
    }
    Invoke-Logged $pyenv @('install', $PyenvPython)
    $script:Py = Join-Path $PyenvHome "versions\$PyenvPython\python.exe"
    $script:PyVersion = $PyenvPython
    if (-not $DryRun -and -not (Test-Path $script:Py)) { Fail "pyenv-win didn't install $($script:Py); see above." }
    Say '  (Only this project uses it; your default python is unchanged.)'
}

if ($needPipenv) {
    Step 'pipenv'
    if (Test-Command pipx) {
        $pipx = @('pipx')
    } else {
        Invoke-Logged $script:Py @('-m', 'pip', 'install', '--user', '--upgrade', 'pipx')
        $pipx = @($script:Py, '-m', 'pipx')
    }
    $pipxArgs = @($pipx | Select-Object -Skip 1)
    Invoke-Logged $pipx[0] ($pipxArgs + @('install', 'pipenv'))
    Invoke-Logged $pipx[0] ($pipxArgs + @('ensurepath'))
    $newWindow = $true
    if ($DryRun) {
        $script:Pipenv = 'pipenv'
    } else {
        $bin = Get-Output $pipx[0] ($pipxArgs + @('environment', '--value', 'PIPX_BIN_DIR'))
        if (-not $bin) { $bin = Join-Path $env:USERPROFILE '.local\bin' }
        $script:Pipenv = Join-Path ([string]@($bin)[0]).Trim() 'pipenv.exe'
        if (-not (Test-Path $script:Pipenv)) { Fail "pipx installed pipenv, but it isn't at $($script:Pipenv); open a new PowerShell and run setup.ps1 again." }
    }
}

if ($needNode) {
    if ($needNvm) {
        Step 'nvm-windows'
        if (-not (Test-Command winget)) {
            Fail ("winget isn't available, so nvm-windows can't be installed for you. Install it from " +
                'https://github.com/coreybutler/nvm-windows/releases (nvm-setup.exe), open a new PowerShell, ' +
                'and run setup.ps1 again.')
        }
        # -1978335189: already installed and up to date.
        Invoke-Logged 'winget' @('install', '--exact', '--id', $NvmWingetId,
            '--accept-source-agreements', '--accept-package-agreements') @(0, -1978335189)
        if ($DryRun) {
            $nvm = 'nvm'
        } else {
            Update-SessionEnvironment
            $nvm = Find-Nvm
            if (-not $nvm) { Fail "nvm-windows was installed, but this PowerShell can't find it yet; open a new one and run setup.ps1 again." }
        }
    }
    Step 'Node.js (current LTS)'
    Invoke-Logged $nvm @('install', 'lts')
    Say '  (nvm-windows may ask for administrator rights to switch Node.js versions.)'
    Invoke-Logged $nvm @('use', 'lts')
    $newWindow = $true
    if (-not $DryRun) {
        Update-SessionEnvironment
        if ($env:NVM_SYMLINK -and (($env:Path -split ';') -notcontains $env:NVM_SYMLINK)) {
            $env:Path = "$env:NVM_SYMLINK;$env:Path"
        }
        if (-not (Find-Node)) { Fail "nvm-windows installed Node.js, but it isn't usable here yet; open a new PowerShell and run setup.ps1 again." }
    }
}

# --- The project's dependencies -----------------------------------------------------------

Step 'Backend dependencies (backend\)'
Push-Location (Join-Path $Root 'backend')
try {
    # Keep a working virtualenv; otherwise make one with the Python found above.
    $keep = (-not $DryRun) -and (Test-Succeeds $script:Pipenv @('--venv')) -and
        (Test-Succeeds $script:Pipenv @('run', 'python', '-c',
            "import sys; sys.exit(sys.version_info[:2] < ($($MinPython.Major), $($MinPython.Minor)))"))
    if ($keep) {
        Invoke-Logged $script:Pipenv @('install', '--dev')
    } else {
        Invoke-Logged $script:Pipenv @('install', '--dev', '--python', $script:Py)
    }
} finally {
    Pop-Location
}

Step 'Frontend dependencies (frontend\)'
Push-Location (Join-Path $Root 'frontend')
try {
    Invoke-Logged 'npm' @('install')
} finally {
    Pop-Location
}

# --- Next steps --------------------------------------------------------------------------

if ($DryRun) { exit 0 }
Step 'Done'
if ($newWindow) { Say 'Open a new PowerShell window first, so it finds what was just installed.' }
Say 'Try it offline, on mock data (two windows):'
Say '  cd backend; $env:IG_MOCK_MODE = "1"; pipenv run uvicorn api:app --reload'
Say '  cd frontend; npm run dev -- --mock          # then open http://localhost:3000'
Say ''
Say 'For real searches, set up Gmail and (optionally) Firebase: see backend\README.md.'
