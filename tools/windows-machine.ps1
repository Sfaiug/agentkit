# This Windows PC's Linux machine, where ak's server runs, as tools/linux-machine.sh's is a Mac's: a
# WSL2 Debian distro named ak. Windows PowerShell 5.1 and PowerShell 7 dot-source this file. Each
# name reaches wsl.exe's command line unquoted, so is checked whole: \z, unlike $, admits no newline.

function Assert-WslName([string]$Name) { $ErrorActionPreference = 'Stop'; if ($Name -cnotmatch '\A[A-Za-z0-9._-]{1,64}\z') { throw "windows-machine: invalid name '$Name'" } }
function Assert-WslUser([string]$User) {
  $ErrorActionPreference = 'Stop'; if ($User -cnotmatch '\A[a-z_][a-z0-9_-]{0,31}\z' -or $User -in 'root', 'nobody') { throw "windows-machine: invalid account '$User'" }
}

# wsl.exe run with $Line, output on the console; throws unless it exits 0.  $Stdin goes in as UTF-8, LF
# only, past PowerShell's pipe, whose CRLF sh misreads, and the pipe's writer, which Windows PowerShell starts
# with the console encoding's BOM: it starts under one without, then the caller's encoding and reader, unread input and all, come back.
function Invoke-Wsl([string]$Line, $Stdin) {
  $ErrorActionPreference = 'Stop'; $start = [Diagnostics.ProcessStartInfo]::new('wsl.exe', $Line)
  $start.UseShellExecute = $false; $start.RedirectStandardInput = $null -ne $Stdin
  $was = [Console]::InputEncoding; $bom = $start.RedirectStandardInput -and $was.GetPreamble().Length
  if ($bom) { $reader = [Console]::In; [Console]::InputEncoding = [Text.UTF8Encoding]::new($false) }
  try { $wsl = [Diagnostics.Process]::Start($start) } finally { if ($bom) { [Console]::InputEncoding = $was; [Console]::SetIn($reader) } }
  if ($null -ne $Stdin) {
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes(([string]$Stdin).Replace("`r", ''))
    $pipe = $wsl.StandardInput.BaseStream; $pipe.Write($bytes, 0, $bytes.Length); $pipe.Close()
  }
  $wsl.WaitForExit(); if ($wsl.ExitCode -ne 0) { throw "windows-machine: wsl.exe $Line exited $($wsl.ExitCode)" }
}

# WSL's ASCII names and flags come through in UTF-8 or with a NUL after each byte in UTF-16LE.
function Get-WslOutput { (& wsl.exe @args) -replace "`0", '' }

# Some WSL builds reject --install --help and even global --help exits nonzero.
# In global usage, --name must be nested under --install (also offered by --mount).
function Test-WslInstallName {
  $nameOption = '(?<![\w-])--name(?![\w-])'
  $usage = Get-WslOutput --install --help 2>$null
  if ($LASTEXITCODE -ne 0) { $usage = Get-WslOutput --help }
  elseif (-not ($usage -cmatch '^\s*--(install|mount)(\s|$)')) { return [bool]($usage -cmatch $nameOption) }
  $depth = $null
  foreach ($line in $usage) {
    if ($line -cnotmatch '^(\s*)(--[\w-]+)(?:[,\s]|$)') { continue }
    if ($Matches[2] -ceq '--install') { $depth = $Matches[1].Length }
    elseif ($null -eq $depth) { continue }
    elseif ($Matches[1].Length -le $depth) { break }
    if ($line -cmatch $nameOption) { return $true }
  }
  return $false
}

# No header ends in a number; a new host's list fails.
function Get-WslVersion([string]$Distro) {
  $ErrorActionPreference = 'Stop'; $lines = Get-WslOutput -l -v; if ($LASTEXITCODE -ne 0) { return $null }
  foreach ($line in $lines) {
    $fields = -split ($line -replace '\*', '')
    if ($fields.Count -ge 3 -and $fields[0] -eq $Distro -and $fields[-1] -match '\A\d+\z') { return $fields[-1] }
  }
}

# What the machine takes of the PC's $Total, by the rule of linux_share in tools/linux-machine.sh.
function Get-LinuxShare([int]$Total, [int]$Floor) {
  $ErrorActionPreference = 'Stop'
  if ($Total -lt 1 -or $Floor -lt 0) { throw "windows-machine: no share of $Total above $Floor" }
  $keep = [int][math]::Floor($Total / 4); $half = [int][math]::Floor($Total / 2)
  if ($Floor -gt $half) { $Floor = $half }
  if ($keep -lt $Floor) { $keep = $Floor }
  return $Total - $keep
}

# WSL2's size, in a .wslconfig that appears whole or not at all; one already there is the user's.
function Ensure-WslConfig([string]$HomeDir, [int]$MemoryGb, [int]$Processors) {
  $ErrorActionPreference = 'Stop'
  $dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($HomeDir)
  $path = [IO.Path]::Combine($dir, '.wslconfig'); if (Test-Path -LiteralPath $path) { return $false }
  $tmp = [IO.Path]::Combine($dir, ".wslconfig.$([guid]::NewGuid().ToString('N'))")
  try {
    [IO.File]::WriteAllText($tmp, "[wsl2]`nmemory=${MemoryGb}GB`nprocessors=$Processors`n", [Text.UTF8Encoding]::new($false))
    [IO.File]::Move($tmp, $path)
  } finally { if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force } }
  return $true
}

# 'reboot-needed' once it had to install WSL itself, else 'ready': $Distro on WSL 2 with account $User,
# sudo, curl and systemd. Every wsl.exe call names its account, so wsl.conf can keep its default user.
function Ensure-WslDistro([string]$Distro = 'ak', [string]$User = 'ak') {
  $ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $false
  Assert-WslName $Distro; Assert-WslUser $User
  & wsl.exe --status | Out-Null
  if ($LASTEXITCODE -ne 0) { Invoke-Wsl '--install --no-distribution'; return 'reboot-needed' }
  $version = Get-WslVersion $Distro
  if ($null -eq $version) {
    $install = '--install -d Debian'
    if ($Distro -cne 'Debian') {
      if (-not (Test-WslInstallName)) {
        throw "windows-machine: run ``wsl --update`` for --name so ak can use its own distro instead of modifying your personal Debian distro"
      }
      $install += " --name $Distro"
    }
    Invoke-Wsl '--set-default-version 2'
    Invoke-Wsl "$install --no-launch"
    $version = Get-WslVersion $Distro
    if ($null -eq $version) { throw "windows-machine: wsl $install registered no $Distro" }
  }
  if ($version -ne '2') { throw "windows-machine: $Distro runs on WSL $version; move it with ``wsl --set-version $Distro 2``" }
  $provision = @'
put() {   # put FILE MODE TEXT [-fT]. sudo skips dotted names. mv -n can succeed without moving.
  tmp=$(mktemp "${1%/*}/.${1##*/}.XXXXXX") || return
  printf '%b' "$3" >"$tmp" && chmod "$2" "$tmp" && [ ! -L "$1" ] && mv "${4:--nT}" "$tmp" "$1" && [ ! -e "$tmp" ] && return
  rm -f "$tmp"; return 1
}
conf="/etc/wsl.conf"
create_conf=false
if [ ! -e "$conf" ] && [ ! -L "$conf" ]; then
  create_conf=true
elif [ -L "$conf" ] || [ ! -f "$conf" ] || ! { cat "$conf" && printf '\r'; } | awk -F '\r' '
  # A final CR gives getline an empty line after a terminal LF without letting a bare backslash continue.
  # Comments and invalid lines skip to LF. Only LF can continue a value.
  { for (n = 1; n <= NF; n++) {
    line = $n; sub(/^[ \t]+/, "", line)
    if (!length(line)) continue
    if (match(line, /^\[[[:alpha:]][[:alnum:]]*/)) {
      # WSL replaces the name immediately but commits its length only after a valid header.
      section = tolower(substr(line, 2, RLENGTH - 1))
      if (substr(line, RLENGTH + 1) !~ /^\][ \t]*(#|$)/) next
      width = length(section)
      if (line ~ /#/) next
      continue
    }
    if (line !~ /^[[:alpha:]][[:alnum:]]*[ \t]*=/) next
    systemd = width == length("boot") && section ~ /^boot/ && tolower(line) ~ /^systemd[ \t]*=/
    sub(/^[^=]*=[ \t]*/, "", line)
    value = ""; quoted = last = 0
    for (i = 1; i <= length(line); i++) {
      c = substr(line, i, 1)
      if (c == "#" && !quoted) break
      if (c == "\\" && i == length(line)) {
        if (n < NF || (getline) <= 0) next
        n = 1; line = $1; i = 0; last = length(value); continue
      }
      if (c == "\\" && substr(line, ++i, 1) !~ /[\\"bnt]/) next
      if (c == "\"") quoted = !quoted
      else value = value c
      if (c !~ /[ \t]/) last = length(value)
    }
    if (systemd && !quoted) { enabled = (tolower(substr(value, 1, last)) == "true"); exit }
    if (quoted || i <= length(line)) next
  } }
  END { exit !enabled }
'; then
  printf 'windows-machine: enable systemd in a regular /etc/wsl.conf file with:\n[boot]\nsystemd=true\n' >&2
  exit 1
fi
record="/etc/ak-host-drive"
if [ -L "$record" ]; then echo "windows-machine: refusing symlink $record" >&2; exit 1; fi
if ! command -v sudo >/dev/null || ! command -v curl >/dev/null || ! command -v systemctl >/dev/null || [ ! -e "/sbin/init" ]; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y sudo curl systemd-sysv
fi
if ! id -u "$1" >/dev/null 2>&1; then
  # Its rule goes first and the account last: one that is there without a rule is somebody's own.
  rule="/etc/sudoers.d/$1" text="$1 ALL=(ALL:ALL) NOPASSWD: ALL\n"
  same_rule() { [ ! -L "$rule" ] && [ -f "$rule" ] && printf '%b' "$text" | cmp -s - "$rule"; }
  published=false
  if [ ! -e "$rule" ] && [ ! -L "$rule" ]; then
    put "$rule" 0440 "$text"
    exec 3<"$rule"
    published=true
  elif ! same_rule; then echo "windows-machine: $rule has no account $1" >&2; exit 1; fi
  useradd -m -s /bin/bash -G sudo "$1" || {
    rc=$?
    # A signal leaves creation uncertain. Undo only our own unchanged file on a reported failure.
    if [ "$rc" -lt 128 ] && $published && same_rule && [ "$rule" -ef /proc/self/fd/3 ]; then rm -f "$rule"; fi
    exit "$rc"
  }
else
  # A uid that is no number fails the test as one out of range does.
  entry=$(getent passwd "$1") && uid=${entry#*:*:} && uid=${uid%%:*}
  case $entry in */nologin | */false) uid=0 ;; esac
  [ "$uid" -ge 1000 ] && [ "$uid" -le 59999 ] || { echo "windows-machine: $1 is a service account" >&2; exit 1; }
fi
if $create_conf; then put "$conf" 0644 '[boot]\nsystemd=true\n'; fi
put "$record" 0644 "/mnt/$2\n" -fT
'@
  $drive = 'c'
  foreach ($path in $env:LOCALAPPDATA, $env:USERPROFILE) {
    if ($path -cmatch '^([A-Za-z]):') { $drive = $Matches[1].ToLowerInvariant(); break }
  }
  Invoke-Wsl "-d $Distro -u root --exec sh -e -s -- $User $drive" $provision
  Invoke-Wsl "--terminate $Distro"   # to start again with the systemd its wsl.conf asks for
  return 'ready'
}

# WSL stops a distro soon after its last process ends, so a scheduled task holds one.
function Ensure-WslKeepAlive([string]$Distro = 'ak', [string]$TaskName = 'agentkit-wsl-keepalive') {
  $ErrorActionPreference = 'Stop'
  Assert-WslName $Distro; Assert-WslName $TaskName
  $action = New-ScheduledTaskAction -Execute 'wsl.exe' -Argument "-d $Distro --exec sh -c `"exec sleep infinity`""
  # Task Scheduler's defaults stop a task after 3 days and on battery.
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  $owner = "$env:USERDOMAIN\$env:USERNAME"
  $triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User $owner))
  try {
    # WSL distros belong to a user. S4U lets that user run the task before interactive logon.
    $principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U
    Register-ScheduledTask $TaskName -Principal $principal -Action $action -Trigger $triggers -Settings $settings -Force | Out-Null
  } catch {
    Register-ScheduledTask $TaskName -Action $action -Trigger $triggers[1] -Settings $settings -Force | Out-Null
    Write-Output 'note: ak starts at logon. Run the installer once as Administrator to start ak at boot before logon.'
  }
  Start-ScheduledTask $TaskName
}

function Install-AkInWsl([string]$Distro = 'ak', [string]$User = 'ak', [string]$InstallUrl = 'https://agorsy.com/install') {
  $ErrorActionPreference = 'Stop'
  Assert-WslName $Distro; Assert-WslUser $User
  if ($InstallUrl -cnotmatch '\Ahttps://[^\s''"\\]+\z') { throw "windows-machine: invalid install URL '$InstallUrl'" }
  # Pass the script via -c without redirecting stdin so wsl.exe inherits the console TTY for first-run prompts.
  $cmd = 'set -o pipefail; curl -fsSL "$1" | sh -s -- --server'
  Invoke-Wsl "-d $Distro -u $User --exec bash -lc `"$($cmd.Replace('"', '\"'))`" _ $InstallUrl"
}
