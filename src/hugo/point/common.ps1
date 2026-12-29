$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type @'
using System; using System.Text; using System.Runtime.InteropServices;
public struct Box { public int L, T, R, B; }
public static class Win {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out Box b);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags);
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr c);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, uint flags);
}
'@
[void][Win]::SetProcessDpiAwarenessContext([IntPtr](-4))  # real pixels on every screen
function Front {
  $h = [Win]::GetForegroundWindow()
  if ($h -eq [IntPtr]::Zero) { return $null }
  $p = [uint32]0; [void][Win]::GetWindowThreadProcessId($h, [ref]$p)
  $t = New-Object System.Text.StringBuilder 512; [void][Win]::GetWindowText($h, $t, 512)
  $b = New-Object Box; [void][Win]::GetWindowRect($h, [ref]$b)
  @{ handle = $h.ToInt64(); process = (Get-Process -Id $p).ProcessName; title = $t.ToString(); box = @($b.L, $b.T, $b.R, $b.B) }
}
# Without this, a PowerShell of its own sees the buttons of older programs as nameless panes.
function Load-Proxies {
  $m = [System.Windows.Automation.AutomationElement].Assembly.GetType('MS.Internal.Automation.ProxyManager')
  if ($m) { $m = $m.GetMethod('LoadDefaultProxies', [Reflection.BindingFlags]'NonPublic, Static') }
  if ($m) { [void]$m.Invoke($null, @()) }
}
