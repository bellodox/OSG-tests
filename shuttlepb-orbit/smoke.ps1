param([string]$Sim, [string]$Out)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force "$Out/io" | Out-Null
$Out = (Resolve-Path $Out).Path; $Sim = (Resolve-Path $Sim).Path
Copy-Item "$PSScriptRoot/orbit.scn" "$Sim/Scenarios/"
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
exit $code
