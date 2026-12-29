# The named controls a person can see in window HANDLE, and the addresses of the pages in it.
# A field's typed text is never read, only its name.
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$T = [System.Windows.Automation.ControlType]
$Tree = [System.Windows.Automation.TreeScope]
function Is($property, $value) { New-Object System.Windows.Automation.PropertyCondition $property, $value }
$root = $A::FromHandle([IntPtr]HANDLE)
$kinds = 'Button', 'SplitButton', 'MenuItem', 'TabItem', 'ListItem', 'CheckBox', 'RadioButton', 'ComboBox', 'Edit', 'Hyperlink', 'TreeItem', 'Slider'
$any = New-Object System.Windows.Automation.OrCondition ([System.Windows.Automation.Condition[]]@($kinds | ForEach-Object { Is $A::ControlTypeProperty $T::$_ }))
$seen = New-Object System.Windows.Automation.AndCondition $any, (Is $A::IsOffscreenProperty $false), (Is $A::IsEnabledProperty $true)
$cache = New-Object System.Windows.Automation.CacheRequest
foreach ($p in $A::NameProperty, $A::ControlTypeProperty, $A::BoundingRectangleProperty) { $cache.Add($p) }
# A browser builds its tree only once somebody asks, so ask, wait, and ask again.
$pages = $root.FindAll($Tree::Descendants, (Is $A::ControlTypeProperty $T::Document))
if (WAIT) { Start-Sleep -Milliseconds 1200; $pages = $root.FindAll($Tree::Descendants, (Is $A::ControlTypeProperty $T::Document)) }
$addresses = @(foreach ($d in $pages) {
    $v = $null
    if ($d.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$v)) { $v.Current.Value }
  })
$secret = $null -ne $root.FindFirst($Tree::Descendants, (Is $A::IsPasswordProperty $true))
$scope = $cache.Activate()
try { $found = $root.FindAll($Tree::Descendants, $seen) } finally { $scope.Dispose() }
$controls = @(foreach ($e in $found) {
    $r = $e.Cached.BoundingRectangle
    if ($e.Cached.Name -and -not $r.IsEmpty -and $r.Width -gt 2 -and $r.Height -gt 2) {
      , @($e.Cached.Name, $e.Cached.ControlType.ProgrammaticName.Substring(12), [int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom)
    }
  })
ConvertTo-Json -Compress -Depth 4 @{ addresses = $addresses; password = $secret; controls = $controls }
