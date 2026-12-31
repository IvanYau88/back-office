# A picture of the windows HANDLES alone, the first at the bottom, never what else is on the
# screen, as base64 JPEG on stdout with the place it shows and their titles as it was taken. No file.
Add-Type -AssemblyName System.Drawing
Add-Type 'using System; using System.Runtime.InteropServices; public static class Frame { [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int a, [Out] int[] b, int n); }'
$shots = @(foreach ($n in HANDLES) {
    $h = [IntPtr]$n; $b = New-Object Box; [void][Win]::GetWindowRect($h, [ref]$b)
    $e = $b; $seen = New-Object int[] 4  # without the unseen edge that Windows keeps for resizing
    if ([Frame]::DwmGetWindowAttribute($h, 9, $seen, 16) -eq 0 -and $seen[2] -gt $seen[0]) { $e.L, $e.T, $e.R, $e.B = $seen }
    if ($b.R -le $b.L -or $b.B -le $b.T) { throw 'no window' }
    $full = New-Object System.Drawing.Bitmap ($b.R - $b.L), ($b.B - $b.T)
    $g = [System.Drawing.Graphics]::FromImage($full)
    $dc = $g.GetHdc(); $ok = [Win]::PrintWindow($h, $dc, 2); $g.ReleaseHdc($dc)
    if (-not $ok) { throw 'no picture' }
    $t = New-Object System.Text.StringBuilder 512; [void][Win]::GetWindowText($h, $t, 512)
    @{ full = $full; b = $b; e = $e; title = $t.ToString() }
  })
$l = ($shots | ForEach-Object { $_.e.L } | Measure-Object -Minimum).Minimum
$t = ($shots | ForEach-Object { $_.e.T } | Measure-Object -Minimum).Minimum
$r = ($shots | ForEach-Object { $_.e.R } | Measure-Object -Maximum).Maximum
$m = ($shots | ForEach-Object { $_.e.B } | Measure-Object -Maximum).Maximum
$s = [Math]::Min(1.0, 1440 / [Math]::Max($r - $l, $m - $t))
$all = New-Object System.Drawing.Bitmap ([int](($r - $l) * $s)), ([int](($m - $t) * $s))
$g = [System.Drawing.Graphics]::FromImage($all)
$g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g.Clear([System.Drawing.Color]::FromArgb(16, 22, 29))
foreach ($w in $shots) {
  $e = $w.e; $b = $w.b
  $to = New-Object System.Drawing.RectangleF (($e.L - $l) * $s), (($e.T - $t) * $s), (($e.R - $e.L) * $s), (($e.B - $e.T) * $s)
  $from = New-Object System.Drawing.RectangleF ($e.L - $b.L), ($e.T - $b.T), ($e.R - $e.L), ($e.B - $e.T)
  $g.DrawImage($w.full, $to, $from, [System.Drawing.GraphicsUnit]::Pixel)
}
$out = New-Object System.IO.MemoryStream
$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
$how = New-Object System.Drawing.Imaging.EncoderParameters 1
$how.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), ([long]85)
$all.Save($out, $codec, $how)
@($all) + @($shots | ForEach-Object { $_.full }) | ForEach-Object { $_.Dispose() }  # this PowerShell stays open
ConvertTo-Json -Compress @{ jpeg = [Convert]::ToBase64String($out.ToArray()); box = @($l, $t, $r, $m); titles = @($shots | ForEach-Object { $_.title }) }
