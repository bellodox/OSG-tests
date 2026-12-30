# Run one crash case in the simulator. -Sim: unpacked release folder with the plugins installed.
param([string]$Sim, [string]$Case, [string]$OsgSim, [string]$Out)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
New-Item -ItemType Directory -Force $Out | Out-Null
$Out = (Resolve-Path $Out).Path
$Sim = (Resolve-Path $Sim).Path
Copy-Item "$here/crash.scn" "$Sim/Scenarios/crash-$Case.scn"
# the native recorder samples every 2 s; count them in simulated time, not wall time
Add-Content "$Sim/SpaceXpanse.cfg" "SystimeSampling = FALSE"
$env:CR_DATA = "$here/replay/$Case.bin"
$env:CR_LOG = "$Out/sim"
$env:CR_APPROACH = '1'
$env:CR_FRAME = '0.001'
$witness = Start-Process node -ArgumentList "$here/witness.mjs", $OsgSim, "$Out/witness" -PassThru -NoNewWindow
foreach ($i in 1..100) { if (Test-Path "$Out/witness/ready") { break }; Start-Sleep -Milliseconds 200 }
# 1 s approach + 0.2 s crash + thruster test, then free coast so the native recorder gets samples
# SpaceXpanse_ng.exe only re-launches this binary and returns at once, so run it directly
$p = Start-Process "$Sim/Modules/Server/SpaceXpanse.exe" -WorkingDirectory $Sim -PassThru -NoNewWindow -ArgumentList "-s crash-$Case -f 0.001 -t 4.2 -p CrashReplay -p OSGSimBridge"
$exited = $p.WaitForExit(300000)
if (-not $exited) { $p.Kill(); Write-Output "simulator timed out" } else { Write-Output "simulator exit code $($p.ExitCode)" }
Start-Sleep 3
New-Item -ItemType File -Force "$Out/witness/stop" | Out-Null
if (-not $witness.WaitForExit(120000)) { $witness.Kill() }
if (Test-Path "$Sim/SpaceXpanse.log") { Copy-Item "$Sim/SpaceXpanse.log" $Out; Get-Content "$Sim/SpaceXpanse.log" -Tail 25 }
if (Test-Path "$Sim/Flights/crash-$Case") { Copy-Item -Recurse "$Sim/Flights/crash-$Case" "$Out/flight" }
if (Test-Path "$Sim/Scenarios/Playback/crash-$Case.scn") { Copy-Item "$Sim/Scenarios/Playback/crash-$Case.scn" "$Out/playback.scn" }
