# One step in window HANDLE: press (WHAT 1) or fill (WHAT 2) the control with this ID and NAME,
# or page down (WHAT 3), back to the top at the end. It asks the control itself through Windows'
# accessibility interface, so the mouse, the keyboard, and the owner's focus are left alone.
# Each Say is returned, never `exit`, which would close the PowerShell the whole task shares.
# ID is a list of numbers; NAME and TEXT are lists of UTF-16 code units, never script.
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, UIAutomationClientsideProviders
Load-Proxies
$A = [System.Windows.Automation.AutomationElement]
$Tree = [System.Windows.Automation.TreeScope]
function Is($property, $value) { New-Object System.Windows.Automation.PropertyCondition $property, $value }
function Say($how) { ConvertTo-Json -Compress @{ how = $how } }
function Words($codes) { -join ($codes | ForEach-Object { [char]$_ }) }
function Pattern($e, $kind) { $p = $null; if ($e.TryGetCurrentPattern($kind::Pattern, [ref]$p)) { $p } }
$root = $A::FromHandle([IntPtr]HANDLE)
if (WHAT -eq 3) {
  $big = $null; $size = 0
  foreach ($e in $root.FindAll($Tree::Subtree, (Is ([System.Windows.Automation.ScrollPattern]::VerticallyScrollableProperty) $true))) {
    $r = $e.Current.BoundingRectangle
    if (-not $r.IsEmpty -and $r.Width * $r.Height -gt $size) { $big = $e; $size = $r.Width * $r.Height }
  }
  if (-not $big) { return Say 'gone' }
  $s = Pattern $big ([System.Windows.Automation.ScrollPattern])
  if ($s.Current.VerticalScrollPercent -ge 99) { $s.SetScrollPercent(-1, 0) }
  else { $s.ScrollVertical([System.Windows.Automation.ScrollAmount]::LargeIncrement) }
  return Say 'done'
}
$e = $root.FindFirst($Tree::Descendants, (Is $A::RuntimeIdProperty ([int[]]ID)))
# The same control, still there and still called what the task was checked against. NAME has its
# spaces tidied and a long name cut, as the model saw it.
if ($e) { $called = @($e.Current.Name -split '\s+' | Where-Object { $_ }) -join ' ' }
if (-not $e -or -not $called.StartsWith((Words NAME), [StringComparison]::Ordinal) -or -not $e.Current.IsEnabled -or $e.Current.IsPassword) { return Say 'gone' }
if (WHAT -eq 2) {
  $v = Pattern $e ([System.Windows.Automation.ValuePattern])
  if (-not $v -or $v.Current.IsReadOnly) { return Say 'refused' }
  $text = Words TEXT
  $v.SetValue($text)
  Start-Sleep -Milliseconds 200
  if ($v.Current.Value.TrimEnd() -ceq $text.TrimEnd()) { return Say 'done' } else { return Say 'refused' }
}
$toggle = Pattern $e ([System.Windows.Automation.TogglePattern])
$invoke = Pattern $e ([System.Windows.Automation.InvokePattern])
$choose = Pattern $e ([System.Windows.Automation.SelectionItemPattern])
$fold = Pattern $e ([System.Windows.Automation.ExpandCollapsePattern])
if ($toggle) { $toggle.Toggle() }
elseif ($invoke) { $invoke.Invoke() }
elseif ($choose) { $choose.Select() }
elseif ($fold) { if ($fold.Current.ExpandCollapseState -eq 'Collapsed') { $fold.Expand() } else { $fold.Collapse() } }
else { return Say 'refused' }
return Say 'done'
