#Requires -Version 7.5
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot
$schema = Join-Path $repo 'schemas/snapshot-v1.schema.json'
$sample = Get-Content -Raw -LiteralPath (Join-Path $repo 'examples/design/neck.snapshot.json')
$matrix = Import-Csv -LiteralPath (Join-Path $repo 'benchmarks/sections-v1.csv')

function Assert-Design($ok, $what) {
    if (-not $ok) { throw "Check failed: $what" }
}
Assert-Design (Test-Json -Json $sample -SchemaFile $schema) 'neck snapshot'
$invalid = @{
    'nonpositive gap' = { param($s) $s.segments[0].gap_mm = 0 }
    'unknown unit' = { param($s) $s.source.original_unit = 'in' }
    'missing Dk' = { param($s) $s.stack.Remove('er') }
    'missing upper plane' = { param($s) $s.stack.kind = 'stripline' }
    'source without provenance' = { param($s) $s.source.kind = 'jlceda-cli' }
    'unknown key' = { param($s) $s.stack.width_mil = 9 }
    'invalid point' = { param($s) $s.segments[1].n.start_mm = @(30) }
    'missing mapping' = { param($s) $s.segments[0].p.ids = @() }
}
foreach ($item in $invalid.GetEnumerator()) {
    $copy = $sample | ConvertFrom-Json -AsHashtable
    & $item.Value $copy
    $serialized = ConvertTo-Json $copy -Depth 16 -Compress
    $accepted = Test-Json -Json $serialized -SchemaFile $schema -ErrorAction SilentlyContinue
    Assert-Design ($accepted -eq $false) $item.Key
}
$inner = $sample | ConvertFrom-Json -AsHashtable
$inner.stack.Remove('coat_mm')
$inner.stack.kind='stripline'
$inner.stack.signal='L3'
$inner.stack.upper_plane='L2:GND'
$inner.stack.lower_plane='L4:GND'
$inner.stack.upper_mm=0.1016
Assert-Design (Test-Json -Json (ConvertTo-Json $inner -Depth 16) -SchemaFile $schema) 'stripline structure'

# Arithmetic checks are specific to the straight, fixed-pitch synthetic fixture.
$neck = $sample | ConvertFrom-Json
$total = 0
foreach ($seg in $neck.segments) {
    foreach ($leg in @($seg.p, $seg.n)) {
        Assert-Design ($leg.start_mm[0] -eq $total -and $leg.end_mm[0] -gt $total) 'contiguous X'
        Assert-Design ($leg.start_mm[1] -eq $leg.end_mm[1]) 'constant Y'
    }
    Assert-Design ($seg.p.end_mm[0] -eq $seg.n.end_mm[0]) 'aligned ends'
    $pitch = $seg.p.start_mm[1] - $seg.n.start_mm[1]
    Assert-Design ([Math]::Abs($pitch - $seg.width_mm - $seg.gap_mm) -lt 1e-9) 'gap convention'
    $total = $seg.p.end_mm[0]
}
Assert-Design ($total -eq 60) 'length'
Assert-Design ($matrix.Count -eq 12 -and ($matrix.id | Sort-Object -Unique).Count -eq 12) 'benchmark IDs'
foreach ($kind in 'microstrip','stripline') {
    $group = @($matrix | Where-Object kind -EQ $kind)
    Assert-Design ($group.Count -eq 6 -and @($group | Where-Object split -EQ 'holdout').Count -eq 2 -and @($group | Where-Object split -EQ 'dev').Count -eq 4) "$kind split"
    foreach ($field in 'width_mm','gap_mm','lower_mm') {
        Assert-Design (($group.$field | Sort-Object -Unique).Count -ge 2) "$kind $field diversity"
    }
}
$pitchNm = [Math]::Round(($neck.segments[1].width_mm + $neck.segments[1].gap_mm) * 1e6)
foreach ($limitNm in 381000,290000) {
    $choices = foreach ($widthNm in 85000,100000,127000) {
        foreach ($gapNm in 127000,154000,169000) {
            if ($widthNm + $gapNm -eq $pitchNm -and 2*$widthNm + $gapNm -le $limitNm) {
                "$widthNm/$gapNm"
            }
        }
    }
    $expected = if ($limitNm -eq 381000) {'85000/169000,100000/154000,127000/127000'} else {''}
    Assert-Design (($choices -join ',') -eq $expected) "geometry candidates at $limitNm nm"
}
'PASS: 2 valid shapes, 8 rejected mutations, 60 mm geometry, 8 dev + 4 holdout, candidate counts 3/0. Not product acceptance.'
