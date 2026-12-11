# agentkit native Windows client installer (Windows PowerShell 5.1+ and PowerShell 7+).
# Manual $args loop (no param(...) block) so --client parses cleanly under PS 5.1.
$ErrorActionPreference = 'Stop'
$HostRe = '^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$'
$Utf8 = [System.Text.UTF8Encoding]::new($false)
$Usage = @('usage: install.ps1 [--client ALIAS] [-HomeDir PATH] [-InstallDir PATH] [-SkipPath] [-h|--help]', '  or:  irm https://agorsy.com/install.ps1 | iex')
$Wsl2 = @('For a local agentkit server on Windows, install WSL2 Debian/Ubuntu:', '  wsl --install -d Debian', 'Then inside WSL2 run:', '  curl -fsSL https://agorsy.com/install | sh')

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

$alias = $null; $homeDir = $null; $installDir = $null; $skipPath = $false
for ($i = 0; $i -lt $args.Count; $i++) {
  $a = [string]$args[$i]
  switch ($a) {
    { $_ -in '-h', '--help' } { $Usage; exit 0 }
    '-SkipPath' { $skipPath = $true }
    { $_ -in '-Client', '--client' } { $i++; if ($i -ge $args.Count) { [Console]::Error.WriteLine("install.ps1: $a requires an alias"); exit 2 }; $alias = [string]$args[$i] }
    '-HomeDir' { $i++; if ($i -ge $args.Count) { [Console]::Error.WriteLine('install.ps1: -HomeDir requires a path'); exit 2 }; $homeDir = [string]$args[$i] }
    '-InstallDir' { $i++; if ($i -ge $args.Count) { [Console]::Error.WriteLine('install.ps1: -InstallDir requires a path'); exit 2 }; $installDir = [string]$args[$i] }
    default { [Console]::Error.WriteLine("install.ps1: unknown option '$a'"); exit 2 }
  }
}

if ([string]::IsNullOrWhiteSpace($homeDir)) { $homeDir = if ($HOME) { $HOME } else { $env:USERPROFILE } }
if ([string]::IsNullOrWhiteSpace($installDir)) { $installDir = [IO.Path]::Combine($homeDir, 'agentkit') }
$stateDir = [IO.Path]::Combine($homeDir, '.agentkit', 'state')
$tmpDir = [IO.Path]::Combine($homeDir, '.agentkit', 'tmp')
$binDir = [IO.Path]::Combine($homeDir, '.local', 'bin')
$serverFile = [IO.Path]::Combine($stateDir, 'server')

if ($null -eq $alias -and (Test-Path -LiteralPath $serverFile -PathType Leaf)) {
  $saved = [IO.File]::ReadAllText($serverFile).Split("`n")[0].Trim()
  if ($saved -cmatch $HostRe) { $alias = $saved }
}
if ($null -eq $alias) {
  $interactive = $false
  try { $interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected } catch {}
  if ($interactive) {
    [Console]::Write('Server SSH alias (Enter for local WSL2 server instructions): ')
    $reply = [Console]::ReadLine()
    $reply = if ($null -ne $reply) { $reply.Trim() } else { '' }
    if ($reply -eq '') { $Wsl2; exit 0 }
    $alias = $reply
  } else {
    [Console]::Error.WriteLine(($Usage + $Wsl2) -join "`n"); exit 2
  }
}
if ($alias -cnotmatch $HostRe) { [Console]::Error.WriteLine("install.ps1: invalid server alias '$alias'"); exit 2 }

foreach ($d in @($stateDir, $tmpDir, $binDir)) { [IO.Directory]::CreateDirectory($d) | Out-Null }
[IO.File]::WriteAllText($serverFile, "$alias`n", $Utf8)

$akPs1 = @'
# agentkit Windows client shim (PS 5.1+ and 7+); delegates to bin/ak when Python 3.11+ exists.
$HostRe = '^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$'
$Utf8 = [System.Text.UTF8Encoding]::new($false)
$homeDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$binAk = [IO.Path]::Combine('__INSTALL_DIR__', 'bin', 'ak')
if (Test-Path -LiteralPath $binAk -PathType Leaf) {
  $py = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
  if ($null -ne $py) {
    & $py.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >$null 2>&1
    if ($LASTEXITCODE -eq 0) { & $py.Source $binAk @args; exit $LASTEXITCODE }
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
$ssh = Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue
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
$akPs1 = $akPs1.Replace('__INSTALL_DIR__', $installDir.Replace("'", "''"))
[IO.File]::WriteAllText([IO.Path]::Combine($binDir, 'ak.ps1'), $akPs1, $Utf8)
$akCmd = '@echo off' + "`r`n" + 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ak.ps1" %*' + "`r`n"
[IO.File]::WriteAllText([IO.Path]::Combine($binDir, 'ak.cmd'), $akCmd, $Utf8)

if (-not $skipPath) {
  $u = Add-PathEntry ([Environment]::GetEnvironmentVariable('Path', 'User')) $binDir
  if ($null -ne $u) { [Environment]::SetEnvironmentVariable('Path', $u, 'User') }
  $p = Add-PathEntry $env:PATH $binDir
  if ($null -ne $p) { $env:PATH = $p }
}
if ($null -eq (Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue)) { [Console]::Error.WriteLine('note: ssh.exe not found; enable Windows OpenSSH Client') }
Write-Output "client: the server is ``ssh $alias``; ``ak`` runs the menu there"
