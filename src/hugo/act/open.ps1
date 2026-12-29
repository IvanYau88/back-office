# Open a program from the Start menu by its id, or with SITE 1 a web page in the owner's own
# browser. WHERE is a list of UTF-16 code units.
$where = -join (WHERE | ForEach-Object { [char]$_ })
if (SITE) { if ($where -cnotmatch '^https://') { throw 'not a page' }; Start-Process $where }
else { Start-Process explorer.exe "`"shell:AppsFolder\$where`"" }
ConvertTo-Json -Compress @{ how = 'done' }
