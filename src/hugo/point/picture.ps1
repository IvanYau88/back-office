# A picture of window HANDLE alone, never what lies over it, as base64 PNG on stdout. No file.
Add-Type -AssemblyName System.Drawing
$b = New-Object Box; [void][Win]::GetWindowRect([IntPtr]HANDLE, [ref]$b)
$w = $b.R - $b.L; $t = $b.B - $b.T
$full = New-Object System.Drawing.Bitmap $w, $t
$g = [System.Drawing.Graphics]::FromImage($full)
$dc = $g.GetHdc(); $ok = [Win]::PrintWindow([IntPtr]HANDLE, $dc, 2); $g.ReleaseHdc($dc)
if (-not $ok) { throw 'no picture' }
$s = [Math]::Min(1.0, 1280 / [Math]::Max($w, $t))
$small = New-Object System.Drawing.Bitmap $full, ([int]($w * $s)), ([int]($t * $s))
$m = New-Object System.IO.MemoryStream
$small.Save($m, [System.Drawing.Imaging.ImageFormat]::Png)
ConvertTo-Json -Compress @{ png = [Convert]::ToBase64String($m.ToArray()) }
