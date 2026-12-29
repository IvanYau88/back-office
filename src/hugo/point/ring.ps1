# Rings around the box at X, Y, WIDE by HIGH real pixels, for SECONDS. The window over the screen lets every
# click through, never takes the focus, and closes itself. It goes away when the front window
# is not HANDLE any more. Nothing is drawn if it already is not.
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
if ([Win]::GetForegroundWindow().ToInt64() -ne HANDLE) { ConvertTo-Json -Compress @{ drawn = $false }; exit }
[xml]$x = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" WindowStyle="None"
  AllowsTransparency="True" Background="Transparent" Topmost="True" ShowInTaskbar="False"
  ShowActivated="False" IsHitTestVisible="False" ResizeMode="NoResize" Left="-32000" Top="-32000"
  Width="200" Height="200">
  <Grid>
    <Border Margin="20" BorderBrush="#CCFFFFFF" BorderThickness="8" CornerRadius="18"/>
    <Border Margin="22" BorderBrush="#FF1F6FEB" BorderThickness="4" CornerRadius="16"/>
    <Border Margin="22" BorderBrush="#FF1F6FEB" BorderThickness="3" CornerRadius="16">
      <Border.Triggers><EventTrigger RoutedEvent="Loaded"><BeginStoryboard><Storyboard RepeatBehavior="Forever">
        <ThicknessAnimation Storyboard.TargetProperty="Margin" From="22" To="0" Duration="0:0:1.4"/>
        <DoubleAnimation Storyboard.TargetProperty="Opacity" From="0.9" To="0" Duration="0:0:1.4"/>
      </Storyboard></BeginStoryboard></EventTrigger></Border.Triggers>
    </Border>
  </Grid>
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
    foreach ($i in 1, 2) { [void][Win]::SetWindowPos($h, [IntPtr](-1), X - 32, Y - 32, WIDE + 64, HIGH + 64, 0x10) }
    # The drawing is in real pixels too, whatever the scale of the screen it landed on.
    $k = 1 / [System.Windows.PresentationSource]::FromVisual($w).CompositionTarget.TransformToDevice.M11
    $w.Content.LayoutTransform = New-Object System.Windows.Media.ScaleTransform $k, $k
  })
$end = (Get-Date).AddSeconds(SECONDS)
$clock = New-Object System.Windows.Threading.DispatcherTimer
$clock.Interval = [TimeSpan]::FromMilliseconds(150)
$clock.Add_Tick({ if ((Get-Date) -gt $end -or [Win]::GetForegroundWindow().ToInt64() -ne HANDLE) { $clock.Stop(); $w.Close() } })
$clock.Start()
[void]$w.ShowDialog()
ConvertTo-Json -Compress @{ drawn = $true }
