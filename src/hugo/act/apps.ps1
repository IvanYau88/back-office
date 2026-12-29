# The programs in the Start menu: name and id.
ConvertTo-Json -Compress -Depth 3 @{ apps = @(Get-StartApps | ForEach-Object { , @($_.Name, $_.AppID) }) }
