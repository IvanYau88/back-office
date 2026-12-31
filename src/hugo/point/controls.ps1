# The named controls a person can see in window HANDLE, what each can do and its state, and the
# addresses of the pages in it. What a field holds is never sent, only whether it is empty.
# SAID adds its plain text: 1 for all of it, 2 for what is in view.
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, UIAutomationClientsideProviders
Load-Proxies
$A = [System.Windows.Automation.AutomationElement]
$T = [System.Windows.Automation.ControlType]
$Tree = [System.Windows.Automation.TreeScope]
$Toggle = [System.Windows.Automation.TogglePattern]::ToggleStateProperty
$Chosen = [System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty
$Fold = [System.Windows.Automation.ExpandCollapsePattern]::ExpandCollapseStateProperty
$Value = [System.Windows.Automation.ValuePattern]::ValueProperty
$Fixed = [System.Windows.Automation.ValuePattern]::IsReadOnlyProperty
function Is($property, $value) { New-Object System.Windows.Automation.PropertyCondition $property, $value }
$root = $A::FromHandle([IntPtr]HANDLE)
$kinds = 'Button', 'SplitButton', 'MenuItem', 'TabItem', 'ListItem', 'CheckBox', 'RadioButton', 'ComboBox', 'Edit', 'Hyperlink', 'TreeItem', 'Slider'
$any = New-Object System.Windows.Automation.OrCondition ([System.Windows.Automation.Condition[]]@($kinds | ForEach-Object { Is $A::ControlTypeProperty $T::$_ }))
$page = New-Object System.Windows.Automation.AndCondition (Is $A::ControlTypeProperty $T::Document), (Is $Fixed $false)
$any = New-Object System.Windows.Automation.OrCondition $any, $page
$seen = New-Object System.Windows.Automation.AndCondition $any, (Is $A::IsOffscreenProperty $false), (Is $A::IsEnabledProperty $true)
$cache = New-Object System.Windows.Automation.CacheRequest
foreach ($p in $A::NameProperty, $A::ControlTypeProperty, $A::BoundingRectangleProperty, $A::RuntimeIdProperty, $A::IsValuePatternAvailableProperty,
  $A::IsInvokePatternAvailableProperty, $A::IsTogglePatternAvailableProperty, $A::IsSelectionItemPatternAvailableProperty,
  $A::IsExpandCollapsePatternAvailableProperty, $Toggle, $Chosen, $Fold, $Value, $Fixed) { $cache.Add($p) }
# A browser builds its tree only once somebody asks, so ask, wait, and ask again.
$pages = $root.FindAll($Tree::Descendants, (Is $A::ControlTypeProperty $T::Document))
if (WAIT) { Start-Sleep -Milliseconds 1200; $pages = $root.FindAll($Tree::Descendants, (Is $A::ControlTypeProperty $T::Document)) }
$addresses = @(foreach ($d in $pages) {
    $v = $null
    # Outside a browser, a document that can be written in is a text the owner has open, not a page.
    $web = $d.Current.FrameworkId -in 'Chrome', 'Gecko'
    if ($d.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$v) -and ($web -or $v.Current.IsReadOnly)) { $v.Current.Value }
  })
$secret = $null -ne $root.FindFirst($Tree::Descendants, (Is $A::IsPasswordProperty $true))
$said = @()
$text = Is $A::ControlTypeProperty $T::Text
if (SAID -eq 2) { $text = New-Object System.Windows.Automation.AndCondition $text, (Is $A::IsOffscreenProperty $false) }
$scope = $cache.Activate()
try {
  if (SAID) { $said = @(foreach ($d in $root.FindAll($Tree::Descendants, $text)) { $d.Cached.Name }) }
  $found = $root.FindAll($Tree::Descendants, $seen)
} finally { $scope.Dispose() }
$controls = @(foreach ($e in $found) {
    $r = $e.Cached.BoundingRectangle
    if ($e.Cached.Name -and -not $r.IsEmpty -and $r.Width -gt 2 -and $r.Height -gt 2) {
      $kind = $e.Cached.ControlType.ProgrammaticName.Substring(12)
      $can = ''; $state = ''
      if ($kind -eq 'Edit' -or $kind -eq 'Document') {
        if ($e.GetCachedPropertyValue($A::IsValuePatternAvailableProperty) -and -not $e.GetCachedPropertyValue($Fixed)) {
          $can = 'type'; $state = if ($e.GetCachedPropertyValue($Value)) { 'has text' } else { 'empty' }
        }
      } else {
        if ($e.GetCachedPropertyValue($A::IsExpandCollapsePatternAvailableProperty)) {
          $can = 'press'
          $f = "$($e.GetCachedPropertyValue($Fold))"; if ($f -eq 'Expanded') { $state = 'open' } elseif ($f -eq 'Collapsed') { $state = 'closed' }
        }
        if ($e.GetCachedPropertyValue($A::IsSelectionItemPatternAvailableProperty)) {
          $can = 'press'; if ($e.GetCachedPropertyValue($Chosen)) { $state = 'chosen' }
        }
        if ($e.GetCachedPropertyValue($A::IsTogglePatternAvailableProperty)) {
          $can = 'press'; $state = if ("$($e.GetCachedPropertyValue($Toggle))" -eq 'On') { 'on' } else { 'off' }
        }
        if ($e.GetCachedPropertyValue($A::IsInvokePatternAvailableProperty)) { $can = 'press' }
      }
      , @($e.Cached.Name, $kind, [int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom, $can, $state, @($e.GetCachedPropertyValue($A::RuntimeIdProperty)))
    }
  })
ConvertTo-Json -Compress -Depth 5 @{ addresses = $addresses; password = $secret; said = $said; controls = $controls }
