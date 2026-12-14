# This Windows PC's Linux machine, where ak's server runs, as tools/linux-machine.sh's is a Mac's: a
# WSL2 distro, Debian by default; Windows PowerShell 5.1 and PowerShell 7 dot-source this file.  Each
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

# $Distro's WSL version in `wsl -l -v`, UTF-16LE read as bytes: no header ends in a number; a new host's list fails.
function Get-WslVersion([string]$Distro) {
  $ErrorActionPreference = 'Stop'; $lines = & wsl.exe -l -v; if ($LASTEXITCODE -ne 0) { return $null }
  foreach ($line in $lines) {
    $fields = -split ([string]$line -replace "[`0*]", '')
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
# sudo, curl and systemd.  Every wsl.exe call names its account, so a wsl.conf there, as Microsoft's
# Debian ships with systemd on, stays.  put writes a file whole under a dotted name, which sudo skips,
# then moves it to that very name if nothing has it, failing if it did not move.  wsl.exe's exits here are answers.
function Ensure-WslDistro([string]$Distro = 'Debian', [string]$User = 'ak') {
  $ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $false
  Assert-WslName $Distro; Assert-WslUser $User
  & wsl.exe --status | Out-Null
  if ($LASTEXITCODE -ne 0) { Invoke-Wsl '--install --no-distribution'; return 'reboot-needed' }
  $version = Get-WslVersion $Distro
  if ($null -eq $version) { Invoke-Wsl '--set-default-version 2'; Invoke-Wsl "--install -d $Distro --no-launch"; $version = Get-WslVersion $Distro }
  if ($null -eq $version) { throw "windows-machine: wsl --install -d $Distro registered no $Distro" }
  if ($version -ne '2') { throw "windows-machine: $Distro runs on WSL $version; move it with ``wsl --set-version $Distro 2``" }
  $provision = @'
put() {   # put FILE MODE TEXT
  tmp=$(mktemp "${1%/*}/.${1##*/}.XXXXXX") || return
  printf '%b' "$3" >"$tmp" && chmod "$2" "$tmp" && mv -nT "$tmp" "$1" && [ ! -e "$tmp" ] && return
  rm -f "$tmp"; return 1
}
if ! command -v sudo >/dev/null || ! command -v curl >/dev/null || ! command -v systemctl >/dev/null || [ ! -e "/sbin/init" ]; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y sudo curl systemd-sysv
fi
if ! id -u "$1" >/dev/null 2>&1; then
  if [ -e "/etc/sudoers.d/$1" ] || [ -L "/etc/sudoers.d/$1" ]; then echo "windows-machine: /etc/sudoers.d/$1 has no account $1" >&2; exit 1; fi
  useradd -m -s /bin/bash "$1"
  usermod -aG sudo "$1" && put "/etc/sudoers.d/$1" 0440 "$1 ALL=(ALL:ALL) NOPASSWD: ALL\n" || {
    userdel -r "$1" || echo "windows-machine: the half-made account $1 is left; run userdel -r $1" >&2
    exit 1
  }
else
  # A uid that is no number fails the test as one out of range does.
  entry=$(getent passwd "$1") && uid=${entry#*:*:} && uid=${uid%%:*}
  case $entry in */nologin | */false) uid=0 ;; esac
  [ "$uid" -ge 1000 ] && [ "$uid" -le 59999 ] || { echo "windows-machine: $1 is a service account" >&2; exit 1; }
fi
[ -e "/etc/wsl.conf" ] || [ -L "/etc/wsl.conf" ] || put "/etc/wsl.conf" 0644 '[boot]\nsystemd=true\n' || exit 1
'@
  Invoke-Wsl "-d $Distro -u root --exec sh -e -s -- $User" $provision
  Invoke-Wsl "--terminate $Distro"   # to start again with the systemd its wsl.conf asks for
  return 'ready'
}

# WSL stops a distro soon after its last process ends, so a task started at each logon holds one.
function Ensure-WslKeepAlive([string]$Distro = 'Debian', [string]$TaskName = 'agentkit-wsl-keepalive') {
  $ErrorActionPreference = 'Stop'
  Assert-WslName $Distro; Assert-WslName $TaskName
  $action = New-ScheduledTaskAction -Execute 'wsl.exe' -Argument "-d $Distro --exec sh -c `"exec sleep infinity`""
  # Task Scheduler's defaults stop a task after 3 days and on battery.
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask $TaskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME") -Settings $settings -Force | Out-Null
  Start-ScheduledTask $TaskName
}

function Install-AkInWsl([string]$Distro = 'Debian', [string]$User = 'ak', [string]$InstallUrl = 'https://agorsy.com/install') {
  $ErrorActionPreference = 'Stop'
  Assert-WslName $Distro; Assert-WslUser $User
  if ($InstallUrl -cnotmatch '\Ahttps://[^\s''"\\]+\z') { throw "windows-machine: invalid install URL '$InstallUrl'" }
  Invoke-Wsl "-d $Distro -u $User --exec bash -ls -- $InstallUrl" 'set -o pipefail; curl -fsSL "$1" | sh -s -- --server'
}
