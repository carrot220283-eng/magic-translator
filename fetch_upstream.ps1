$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$repo = 'carrot220283-eng/magic-book-translation'
$ref = 'main'
$root = 'E:\AGENT\magic-translator\upstream'
$tree = Invoke-RestMethod -Uri "https://data.jsdelivr.com/v1/packages/gh/$repo@$ref" -TimeoutSec 60
$files = New-Object System.Collections.Generic.List[string]
function Walk($node, $prefix) {
  foreach ($f in $node.files) {
    $p = if ($prefix) { "$prefix/$($f.name)" } else { $f.name }
    if ($f.type -eq 'directory') { Walk $f $p } else { $files.Add($p) }
  }
}
Walk $tree ''
"Total files: $($files.Count)"
$ok = 0; $fail = @()
foreach ($p in $files) {
  $dest = Join-Path $root ($p -replace '/', '\')
  $dir = Split-Path $dest -Parent
  if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
  try {
    Invoke-WebRequest -Uri "https://cdn.jsdelivr.net/gh/$repo@$ref/$p" -OutFile $dest -TimeoutSec 60
    $ok++
  } catch { $fail += $p }
}
"Downloaded: $ok"
if ($fail.Count) { "FAILED:"; $fail }
