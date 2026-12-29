# Bring window HANDLE back from the taskbar without making it the active one.
Add-Type 'using System; using System.Runtime.InteropServices; public static class Back { [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int c); }'
[void][Back]::ShowWindowAsync([IntPtr]HANDLE, 4)
Start-Sleep -Milliseconds 600
ConvertTo-Json -Compress @{ how = 'done' }
