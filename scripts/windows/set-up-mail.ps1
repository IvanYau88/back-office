<#
.SYNOPSIS
Set up Hugo's Yahoo mail login without a terminal.

.DESCRIPTION
Run by double-clicking "Set up Hugo mail" on the desktop.

1. A Windows sign-in box asks for the Yahoo address and the Yahoo app password.
2. They are written to the .env file in Hugo's folder inside WSL, readable by its owner only.
   The password goes from the box straight into that file, through a local pipe into WSL.
   It is never shown, logged, put in a command line, or sent anywhere else.
3. Hugo then logs in read-only and lists the mail folders, and a message says whether it worked.

Running it again replaces the saved address and password, for example after revoking an app
password in Yahoo.

With -Check it only confirms it can reach Hugo's folder in WSL, and asks for nothing.

.PARAMETER Distro
The WSL distribution that holds Hugo, such as Ubuntu.

.PARAMETER RepoPath
Hugo's folder inside WSL, as a Linux path with no spaces, such as /home/zoe/back-office.
#>
param(
    [Parameter(Mandatory = $true)] [string] $Distro,
    [Parameter(Mandatory = $true)] [string] $RepoPath,
    [switch] $Check
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
# Text piped into wsl.exe is sent as UTF-8 without a byte order mark.
$OutputEncoding = New-Object System.Text.UTF8Encoding $false
$Title = 'Hugo mail setup'

function Show-Message([string] $Text, [string] $Icon = 'Information') {
    [void][System.Windows.Forms.MessageBox]::Show($Text, $Title, 'OK', $Icon)
}

function Stop-WithError([string] $Text) {
    if ($Check) { Write-Output "FAILED: $Text" } else { Show-Message $Text 'Error' }
    exit 1
}

# The folder is passed to the shell as an argument, never pasted into a command, and must be a
# plain Linux path, so nothing in it can change what runs.
if ($Distro -notmatch '^[A-Za-z0-9._-]+$') { Stop-WithError "'$Distro' is not a WSL distribution name." }
if ($RepoPath -notmatch '^/[A-Za-z0-9._/-]+$') { Stop-WithError "'$RepoPath' is not a plain Linux folder path." }

& wsl.exe -d $Distro -- sh -c 'test -f "$1/hugo.toml"' sh $RepoPath
if ($LASTEXITCODE -ne 0) { Stop-WithError "Hugo's folder $RepoPath was not found in WSL ($Distro)." }

if ($Check) {
    & wsl.exe -d $Distro -- sh -c 'test -f "$1/.env"' sh $RepoPath
    $state = if ($LASTEXITCODE -eq 0) { 'exists' } else { 'not created yet' }
    Write-Output "OK: found Hugo in $Distro at $RepoPath; .env $state."
    exit 0
}

$credential = Get-Credential -Message 'Hugo needs your Yahoo address (User name) and the Yahoo app password you generated for Hugo (Password). Not your normal Yahoo password.'
if ($null -eq $credential) { exit 0 }  # the box was cancelled: nothing changes

$address = $credential.UserName.Trim().TrimStart('\')
$password = $credential.GetNetworkCredential().Password.Trim()
$credential = $null

if ($address -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') {
    Stop-WithError "'$address' does not look like an email address. Nothing was saved."
}
if ($password.Length -lt 8 -or $password -match "[`r`n]") {
    Stop-WithError 'That app password looks wrong: Yahoo app passwords are 16 letters. Nothing was saved.'
}

$content = "YAHOO_ADDRESS=$address`nYAHOO_APP_PASSWORD=$password`n"
$content | & wsl.exe -d $Distro -- sh -c 'umask 077 && cat > "$1/.env.new" && chmod 600 "$1/.env.new" && mv "$1/.env.new" "$1/.env"' sh $RepoPath
$saved = $LASTEXITCODE
$content = $null
$password = $null
[System.GC]::Collect()
if ($saved -ne 0) { Stop-WithError 'Could not write the .env file. Nothing was changed.' }

# Log in read-only and list the folders. Hugo's errors never contain the password.
$output = & wsl.exe -d $Distro -- bash -lc 'cd "$1" && uv run --quiet hugo mail folders 2>&1' bash $RepoPath
$listed = $LASTEXITCODE
$text = ($output | Where-Object { $_ -notmatch 'UV_NATIVE_TLS' } | Select-Object -Last 8) -join "`n"
if ($listed -eq 0) {
    Show-Message "Saved. Hugo can read your Yahoo mail (read-only).`n`n$text`n`nYou can tell your PC session that .env is done."
} else {
    Show-Message "Saved, but the login check failed:`n`n$text`n`nCheck the app password in Yahoo and run this again." 'Warning'
    exit 1
}
