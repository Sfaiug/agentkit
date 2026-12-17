# agentkit Windows installer (Windows PowerShell 5.1+ and PowerShell 7+): ak's server in WSL2 Debian, or a client of one.
# Manual $args loop (no param(...) block) so --server and --client parse cleanly under PS 5.1.
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false   # a native program's exit code is an answer, never a throw
$HostRe = '^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$'
$Utf8 = [System.Text.UTF8Encoding]::new($false)
$Usage = @('usage: install.ps1 [--server | --client ALIAS] [-HomeDir PATH] [-InstallDir PATH] [-MachineHelper PATH] [-SkipPath] [-h|--help]',
  '  or:  irm https://agorsy.com/install.ps1 | iex',
  '--server makes this PC ak''s server, in WSL2 Debian (wsl --install -d Debian --name ak --no-launch); --client ALIAS a client of the server `ssh ALIAS` reaches')

# $text as a PowerShell literal: PowerShell reads each of these quotes as ', so each is doubled.
function ConvertTo-PSLiteral([string]$text) { "'" + ($text -replace "['\u2018-\u201b]", '$&$&') + "'" }

function Add-PathEntry([string]$current, [string]$entry) {
  $norm = $entry.TrimEnd('\', '/'); $parts = @(); $found = $false
  foreach ($p in ([string]$current).Split(';')) {
    $t = $p.Trim()
    if ($t -eq '') { continue }
    if ($t.TrimEnd('\', '/') -ieq $norm) { $found = $true }
    $parts += $t
  }
  if ($found) { return $null }
  return (($parts + $entry) -join ';')
}

$alias = $null; $server = $false; $paths = [ordered]@{}; $skipPath = $false
for ($i = 0; $i -lt $args.Count; $i++) {
  $a = [string]$args[$i]
  switch ($a) {
    { $_ -in '-h', '--help' } { $Usage; exit 0 }
    '-SkipPath' { $skipPath = $true }
    { $_ -in '-Server', '--server' } { $server = $true }
    { $_ -in '-Client', '--client' } { $i++; if ($i -ge $args.Count) { [Console]::Error.WriteLine("install.ps1: $a requires an alias"); exit 2 }; $alias = [string]$args[$i] }
    { $_ -in '-HomeDir', '-InstallDir', '-MachineHelper' } { $i++; if ($i -ge $args.Count) { [Console]::Error.WriteLine("install.ps1: $a requires a path"); exit 2 }; $paths[$a] = [string]$args[$i] }
    default { [Console]::Error.WriteLine("install.ps1: unknown option '$a'"); exit 2 }
  }
}

if ($server -and $null -ne $alias) { [Console]::Error.WriteLine('install.ps1: --server and --client exclude each other'); exit 2 }
# From PowerShell's location, which Set-Location moves without .NET's current directory, and in full for the retry line.
foreach ($k in @($paths.Keys)) {
  if ([string]::IsNullOrWhiteSpace($paths[$k])) { $paths.Remove($k) } else { $paths[$k] = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($paths[$k]) }
}
$homeDir = if ($paths['-HomeDir']) { $paths['-HomeDir'] } elseif ($HOME) { $HOME } else { $env:USERPROFILE }
$installDir = if ($paths['-InstallDir']) { $paths['-InstallDir'] } else { [IO.Path]::Combine($homeDir, 'agentkit') }
$akDir = [IO.Path]::Combine($homeDir, '.agentkit')
$stateDir = [IO.Path]::Combine($akDir, 'state')
$tmpDir = [IO.Path]::Combine($akDir, 'tmp')
$binDir = [IO.Path]::Combine($homeDir, '.local', 'bin')
$serverFile = [IO.Path]::Combine($stateDir, 'server')

if (-not $server -and $null -eq $alias -and (Test-Path -LiteralPath $serverFile -PathType Leaf)) {
  $saved = [IO.File]::ReadAllText($serverFile).Split("`n")[0].Trim()
  if ($saved -cmatch $HostRe) { $alias = $saved }
}
if (-not $server -and $null -eq $alias) {
  $interactive = $false
  try { $interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected } catch {}
  if ($interactive) {
    [Console]::Write('SSH alias of your ak server, or Enter to make this PC the server in WSL2: ')
    $reply = [Console]::ReadLine()
    if ($null -eq $reply) { [Console]::Error.WriteLine('install.ps1: cancelled'); exit 2 }   # input ended: Ctrl+Z, Enter
    if ($reply.Trim() -eq '') { $server = $true } else { $alias = $reply.Trim() }
  } else {
    [Console]::Error.WriteLine($Usage -join "`n"); exit 2
  }
}

if (-not $server) {
  if ($alias -cnotmatch $HostRe) { [Console]::Error.WriteLine("install.ps1: invalid server alias '$alias'"); exit 2 }
  foreach ($d in @($stateDir, $tmpDir)) { [IO.Directory]::CreateDirectory($d) | Out-Null }
  [IO.File]::WriteAllText($serverFile, "$alias`n", $Utf8)
  $akPs1 = @'
# agentkit Windows client shim (PS 5.1+ and 7+); delegates to bin/ak when Python 3.11+ exists.
$PSNativeCommandUseErrorActionPreference = $false
$HostRe = '^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$'
$Utf8 = [System.Text.UTF8Encoding]::new($false)
$homeDir = Split-Path -Parent $PSScriptRoot
$installDir = __INSTALL_DIR__
$binAk = [IO.Path]::Combine($installDir, 'bin', 'ak')
if (Test-Path -LiteralPath $binAk -PathType Leaf) {
  foreach ($py in @(Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue)) {
    # A python.exe that cannot start leaves $LASTEXITCODE unchanged; reset it before probing.
    $global:LASTEXITCODE = 1
    $ok = $false
    try {
      & { $ErrorActionPreference = 'SilentlyContinue'; & $py.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >$null 2>&1 }
      $ok = ($LASTEXITCODE -eq 0)
    } catch {}
    if ($ok) {
      # Pass $homeDir via AK_CLIENT_HOME so caller and child ssh keep their HOME/USERPROFILE;
      # older checkouts that ignore AK_CLIENT_HOME still accept home= directly on client_hop.
      $hop = [IO.Path]::Combine($installDir, 'agentkit', 'client_hop.py')
      $legacyHop = $false
      try { $legacyHop = (Test-Path -LiteralPath $hop -PathType Leaf) -and -not ([IO.File]::ReadAllText($hop).Contains('AK_CLIENT_HOME')) } catch {}
      $rc = 1
      $prevHome = $env:AK_CLIENT_HOME
      try {
        $env:AK_CLIENT_HOME = $homeDir
        $global:LASTEXITCODE = 1
        if ($legacyHop) {
          & $py.Source -c 'import sys; sys.path[:1] == [''''] and sys.path.pop(0); import os, pathlib; sys.path.insert(0, str(pathlib.Path(sys.argv[1]).resolve().parent.parent)); from agentkit import client_hop as h; a = sys.argv[2:]; s, r = (''attach'', a) if not a or a[0].startswith(''-'') else (a[0], a[1:]); p = os.environ[''AK_CLIENT_HOME'']; sys.exit(h.client_menu(h.server_alias(p), dry_run=bool(r), home=p) if s == ''attach'' and r in ([], [''--dry-run'']) else h.cli(a))' $binAk @args
        } else {
          & $py.Source $binAk @args
        }
        $rc = $LASTEXITCODE
      } finally {
        $env:AK_CLIENT_HOME = $prevHome
      }
      exit $rc
    }
  }
}
$dryRun = $false
$i = if ($args.Count -gt 0 -and [string]$args[0] -ceq 'attach') { 1 } else { 0 }
for (; $i -lt $args.Count; $i++) {
  $a = [string]$args[$i]
  if ($a -eq '-h' -or $a -eq '--help') { Write-Output 'usage: ak [attach] [--dry-run] [-h|--help]'; exit 0 }
  elseif ($a -eq '--dry-run') { $dryRun = $true }
  else { [Console]::Error.WriteLine("ak: unknown command '$a' (client mode: ak, attach, --dry-run, --help)"); exit 2 }
}
$serverFile = [IO.Path]::Combine($homeDir, '.agentkit', 'state', 'server')
if (-not (Test-Path -LiteralPath $serverFile -PathType Leaf)) { [Console]::Error.WriteLine("ak: missing $serverFile"); exit 2 }
$alias = [IO.File]::ReadAllText($serverFile).Split("`n")[0].Trim()
if ($alias -cnotmatch $HostRe) { [Console]::Error.WriteLine("ak: invalid server alias '$alias'"); exit 2 }
if ($dryRun) { Write-Output "would run ssh -t $alias ak --client"; exit 0 }
$ssh = Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue -TotalCount 1
if ($null -eq $ssh) { [Console]::Error.WriteLine('ak: ssh.exe not found; enable Windows OpenSSH Client'); exit 1 }
$takersFile = [IO.Path]::Combine($homeDir, '.agentkit', 'tmp', 'takers')
$takers = @()
if (Test-Path -LiteralPath $takersFile -PathType Leaf) {
  $raw = [IO.File]::ReadAllText($takersFile).Replace("`r`n", "`n")
  if ($raw -ne '') {
    if ($raw.EndsWith("`n")) { $raw = $raw.Substring(0, $raw.Length - 1) }
    $ok = $true; $cand = @()
    foreach ($line in $raw.Split("`n")) { if ($line -cnotmatch $HostRe) { $ok = $false; break }; $cand += $line }
    if ($ok) { $takers = $cand }
  }
}
$opts = if ($takers.Count -gt 0) { @('-o', 'ConnectTimeout=10') } else { @() }
& $ssh.Source @opts -t $alias ak --client
$code = $LASTEXITCODE
if ($code -ne 255) {
  try {
    $lines = @($null | & $ssh.Source -o BatchMode=yes -o ConnectTimeout=10 $alias '"$HOME"/.local/bin/ak standby --takers' 2>$null)
    if ($LASTEXITCODE -eq 0) {
      $ok = $true
      foreach ($line in $lines) { if ([string]$line -cnotmatch $HostRe) { $ok = $false; break } }
      if ($ok) {
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($takersFile)) | Out-Null
        $tmpFile = "$takersFile.$PID"
        $body = if ($lines.Count -gt 0) { ($lines -join "`n") + "`n" } else { '' }
        [IO.File]::WriteAllText($tmpFile, $body, $Utf8)
        Move-Item -LiteralPath $tmpFile -Destination $takersFile -Force -ErrorAction Stop
      }
    }
  } catch {}
  exit $code
}
foreach ($taker in $takers) {
  & $ssh.Source @opts -t $taker ak --client
  $code = $LASTEXITCODE
  if ($code -ne 255) { break }
}
exit $code
'@
  $akPs1 = $akPs1.Replace('__INSTALL_DIR__', (ConvertTo-PSLiteral $installDir))
} else {
  [IO.Directory]::CreateDirectory($akDir) | Out-Null
  $helper = [IO.Path]::Combine([string]$PSScriptRoot, 'tools', 'windows-machine.ps1')
  if ($paths['-MachineHelper']) { . $paths['-MachineHelper'] }
  elseif ($PSScriptRoot -and (Test-Path -LiteralPath $helper -PathType Leaf)) { . $helper }
  else { . ([scriptblock]::Create((Invoke-RestMethod 'https://agorsy.com/windows-machine.ps1'))) }   # irm | iex has no folder
  # Windows keeps 24 GB and 2 cores at least, as macOS does beside its Linux machine.
  $memoryGb = Get-LinuxShare ([math]::Floor((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)) 24
  $changed = Ensure-WslConfig $homeDir $memoryGb (Get-LinuxShare ([Environment]::ProcessorCount) 2)
  if ((Ensure-WslDistro -Distro ak -User ak) -eq 'reboot-needed') {
    $retry = if ($PSCommandPath) { '& ' + (ConvertTo-PSLiteral $PSCommandPath) } else { '& ([scriptblock]::Create((irm https://agorsy.com/install.ps1)))' }
    $retry += ' --server'
    foreach ($k in $paths.Keys) { $retry += " $k $(ConvertTo-PSLiteral $paths[$k])" }
    if ($skipPath) { $retry += ' -SkipPath' }
    Write-Output 'WSL2 is installed. Restart Windows, then run in PowerShell:', "  $retry"
    # wsl --status failed, saying WSL was missing; return, as exit would close irm | iex's window and this message with it.
    $global:LASTEXITCODE = 0; return
  }
  # Ensure-WslDistro stopped ak, so a distro running now holds WSL2 at the size it started with; none may fail the list.
  if ($changed -and @(@(& wsl.exe -l --running -q) -replace "`0" -match '\A\s*[\w.-]+\s*\z').Count) {
    Write-Output 'note: `wsl --shutdown` applies the new .wslconfig limits; it stops every running WSL distro'
  }
  $global:LASTEXITCODE = 0
  Ensure-WslKeepAlive -Distro ak
  Install-AkInWsl -Distro ak -User ak
  Remove-Item -LiteralPath $serverFile -Force -ErrorAction SilentlyContinue   # a client's record would make the next run one again
  $akPs1 = @'
# agentkit Windows server shim (PS 5.1+ and 7+): ak in WSL2 Debian, as its account ak, on this terminal.  Windows
# PowerShell 5.1 drops an empty argument to a native program and strips embedded double quotes, so ak's words go as
# one Base64 word of NUL-joined UTF-8, which a python3 line with no space, double quote or backslash unpacks.
$PSNativeCommandUseErrorActionPreference = $false
if (($args -join '').Contains("`0")) { [Console]::Error.WriteLine('ak: an argument holds a NUL character'); exit 2 }
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((@('~/.local/bin/ak') + $args) -join "`0"))
# A wsl.exe that cannot start throws, leaving $LASTEXITCODE as it was.
try { & wsl.exe -d ak -u ak --exec python3 -c "o=__import__('os');a=[x.decode()for(x)in(__import__('base64').b64decode(__import__('sys').argv[1]).split(bytes(1)))];o.execv(o.path.expanduser(a[0]),a)" $b64 } catch { [Console]::Error.WriteLine("ak: $_"); exit 1 }
exit $LASTEXITCODE
'@
}
[IO.Directory]::CreateDirectory($binDir) | Out-Null
[IO.File]::WriteAllText([IO.Path]::Combine($akDir, 'ak.ps1'), $akPs1, $Utf8)
$akCmd = '@echo off' + "`r`n" + 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\..\.agentkit\ak.ps1" %*' + "`r`n"
$akCmdPath = [IO.Path]::Combine($binDir, 'ak.cmd')
[IO.File]::WriteAllText($akCmdPath, $akCmd, $Utf8)
# On PATH an older ak.ps1 shadows ak.cmd even when Restricted prevents it from running.
[IO.File]::Delete([IO.Path]::Combine($binDir, 'ak.ps1'))

if (-not $skipPath) {
  if ($binDir.Contains(';')) {
    [Console]::Error.WriteLine("note: PATH unchanged because the directory contains a semicolon. Run ak with & $(ConvertTo-PSLiteral $akCmdPath)")
  } else {
    $u = Add-PathEntry ([Environment]::GetEnvironmentVariable('Path', 'User')) $binDir
    if ($null -ne $u) { [Environment]::SetEnvironmentVariable('Path', $u, 'User') }
    $p = Add-PathEntry $env:PATH $binDir
    if ($null -ne $p) { $env:PATH = $p }
  }
}
if ($server) { Write-Output 'server: ak runs in its own WSL2 distro named ak; `ak` opens its menu from any terminal' } else {
  if ($null -eq (Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue)) { [Console]::Error.WriteLine('note: ssh.exe not found; enable Windows OpenSSH Client') }
  Write-Output "client: the server is ``ssh $alias``; ``ak`` runs the menu there"
}
