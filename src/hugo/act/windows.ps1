# The windows of programs that are open now: number, owner's number, program, title, place, and
# whether it is minimized. Nothing inside one is read.
Add-Type @'
using System; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class Tops {
  public delegate bool Each(IntPtr h, IntPtr x);
  [DllImport("user32.dll")] static extern bool EnumWindows(Each f, IntPtr x);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint c);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int n);
  public static List<IntPtr> All() {
    var all = new List<IntPtr>();
    EnumWindows((h, x) => { int hidden; DwmGetWindowAttribute(h, 14, out hidden, 4); if (IsWindowVisible(h) && hidden == 0) all.Add(h); return true; }, IntPtr.Zero);
    return all;
  }
}
'@
$list = @(foreach ($h in [Tops]::All()) {
    $p = [uint32]0; [void][Win]::GetWindowThreadProcessId($h, [ref]$p)
    $t = New-Object System.Text.StringBuilder 512; [void][Win]::GetWindowText($h, $t, 512)
    $b = New-Object Box; [void][Win]::GetWindowRect($h, [ref]$b)
    $name = (Get-Process -Id $p -ErrorAction SilentlyContinue).ProcessName
    if ($name -and $b.R -gt $b.L -and $b.B -gt $b.T) {
      , @($h.ToInt64(), [Tops]::GetWindow($h, 4).ToInt64(), $name, $t.ToString(), $b.L, $b.T, $b.R, $b.B, [int][Tops]::IsIconic($h))
    }
  })
ConvertTo-Json -Compress -Depth 3 @{ windows = $list }
