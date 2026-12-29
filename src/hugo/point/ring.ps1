# Rings around the point X, Y, in real pixels, for SECONDS. The window over the screen lets every
# click through, never takes the focus, and closes itself. It goes away when the front window
# is not HANDLE any more. Nothing is drawn if it already is not.
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
if ([Win]::GetForegroundWindow().ToInt64() -ne HANDLE) { ConvertTo-Json -Compress @{ drawn = $false }; exit }
[xml]$x = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" WindowStyle="None"
  AllowsTransparency="True" Background="Transparent" Topmost="True" ShowInTaskbar="False"
  ShowActivated="False" IsHitTestVisible="False" ResizeMode="NoResize" Left="-32000" Top="-32000"
  Width="SIZE" Height="SIZE">
  <Viewbox><Grid Width="200" Height="200">
    <Ellipse Width="120" Height="120" Stroke="#CCFFFFFF" StrokeThickness="11"/>
    <Ellipse Width="117" Height="117" Stroke="#FF1F6FEB" StrokeThickness="7"/>
    <Ellipse Width="117" Height="117" Stroke="#FF1F6FEB" StrokeThickness="4" RenderTransformOrigin="0.5,0.5">
      <Ellipse.RenderTransform><ScaleTransform/></Ellipse.RenderTransform>
      <Ellipse.Triggers><EventTrigger RoutedEvent="Loaded"><BeginStoryboard><Storyboard RepeatBehavior="Forever">
        <DoubleAnimation Storyboard.TargetProperty="RenderTransform.ScaleX" From="1" To="1.65" Duration="0:0:1.4"/>
        <DoubleAnimation Storyboard.TargetProperty="RenderTransform.ScaleY" From="1" To="1.65" Duration="0:0:1.4"/>
        <DoubleAnimation Storyboard.TargetProperty="Opacity" From="0.9" To="0" Duration="0:0:1.4"/>
      </Storyboard></BeginStoryboard></EventTrigger></Ellipse.Triggers>
    </Ellipse>
  </Grid></Viewbox>
</Window>
'@
$w = [Windows.Markup.XamlReader]::Load((New-Object System.Xml.XmlNodeReader $x))
$w.Add_SourceInitialized({
    $h = (New-Object System.Windows.Interop.WindowInteropHelper $w).Handle
    # layered, click-through, no focus, not in Alt+Tab
    [void][Win]::SetWindowLong($h, -20, ([Win]::GetWindowLong($h, -20) -bor 0x80000 -bor 0x20 -bor 0x8000000 -bor 0x80))
  })
$w.Add_ContentRendered({
    $h = (New-Object System.Windows.Interop.WindowInteropHelper $w).Handle
    # Twice: a move to a screen with another scale resizes the window once.
    foreach ($i in 1, 2) { [void][Win]::SetWindowPos($h, [IntPtr](-1), X - SIZE / 2, Y - SIZE / 2, SIZE, SIZE, 0x10) }
  })
$end = (Get-Date).AddSeconds(SECONDS)
$clock = New-Object System.Windows.Threading.DispatcherTimer
$clock.Interval = [TimeSpan]::FromMilliseconds(150)
$clock.Add_Tick({ if ((Get-Date) -gt $end -or [Win]::GetForegroundWindow().ToInt64() -ne HANDLE) { $clock.Stop(); $w.Close() } })
$clock.Start()
[void]$w.ShowDialog()
ConvertTo-Json -Compress @{ drawn = $true }
