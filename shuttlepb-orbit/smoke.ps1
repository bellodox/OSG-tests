param([string]$Sim, [string]$Out)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force "$Out/io" | Out-Null
$Out = (Resolve-Path $Out).Path; $Sim = (Resolve-Path $Sim).Path
Copy-Item "$PSScriptRoot/orbit.scn" "$Sim/Scenarios/"
$env:ORBIT_TARGET = "Moon"      # adds the Moon instruments, so the check covers them
$env:ORBIT_CEILING_KM = "600000"
$env:ORBIT_IO = "$Out/io"; $env:ORBIT_CMD_TIMEOUT = "60"
$simulator = Start-Process "$Sim/Modules/Server/SpaceXpanse.exe" -WorkingDirectory $Sim -PassThru `
  -ArgumentList "-s orbit -f 0.01 -p OrbitCrew"
try { python "$PSScriptRoot/smoke.py" "$Out/io"; $code = $LASTEXITCODE }
finally {
  if ($simulator.HasExited) { "simulator exited early with code $($simulator.ExitCode)" }
  Stop-Process -Id $simulator.Id -Force -ErrorAction SilentlyContinue
  Copy-Item "$Sim/SpaceXpanse.log" $Out -ErrorAction SilentlyContinue
  Get-Content "$Out/SpaceXpanse.log" -ErrorAction SilentlyContinue | Select-String "OrbitCrew|rror|PB-01" | Select-Object -First 40
}
$files = Get-ChildItem "$Sim/Flights" -Recurse -File -ErrorAction SilentlyContinue
$files | ForEach-Object { "recorded $($_.FullName.Substring($Sim.Length)) $($_.Length) bytes" }
$kept = $files | Where-Object { $_.Directory.Name -eq 'attempt-a001' -and $_.Name -like '*.pos' -and $_.Length -gt 0 }
$scn = Test-Path "$Sim/Scenarios/Playback/attempt-a001.scn"
if ($kept -and $scn -and (Test-Path "$Sim/Flights/orbit")) { "PASS records each attempt for replay" }
else { "FAIL records each attempt for replay"; $code = 1 }
Copy-Item "$Sim/Flights" "$Out/Flights" -Recurse -ErrorAction SilentlyContinue
exit $code
