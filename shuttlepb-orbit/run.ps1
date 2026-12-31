# Start the model server, the simulator and the crew. Stops when orbit is reached or time is up.
param([string]$Sim, [string]$Llama, [string]$Model, [string]$Multi, [string]$Compute,
      [string]$Data, [string]$Out, [string]$Run, [double]$Minutes = 30, [int]$Thinking = 1)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Out, $Data, "$Out/io" | Out-Null
$Out = (Resolve-Path $Out).Path; $Sim = (Resolve-Path $Sim).Path
Copy-Item "$PSScriptRoot/orbit.scn" "$Sim/Scenarios/"
$env:ORBIT_IO = "$Out/io"; $env:ORBIT_CMD_TIMEOUT = "1800"
$server = Start-Process (Get-ChildItem $Llama -Recurse -Filter llama-server.exe | Select-Object -First 1).FullName `
  -ArgumentList "-m `"$Model`" --port 8080 -c 24576 -np 3 --jinja" -PassThru `
  -RedirectStandardOutput "$Out/llama.out.txt" -RedirectStandardError "$Out/llama.err.txt"
$ready = $false
foreach ($i in 1..300) {
  try { Invoke-RestMethod http://127.0.0.1:8080/health | Out-Null; $ready = $true; break } catch { Start-Sleep 2 }
}
if (-not $ready) { throw "llama-server did not start" }
$simulator = Start-Process "$Sim/Modules/Server/SpaceXpanse.exe" -WorkingDirectory $Sim -PassThru `
  -ArgumentList "-s orbit -f 0.01 -p OrbitCrew"
try {
  python "$PSScriptRoot/crew/crew.py" --io "$Out/io" --out $Out --data $Data --multi $Multi --compute $Compute `
    --run $Run --minutes $Minutes --thinking $Thinking
  $code = $LASTEXITCODE
} finally {
  if ($simulator.HasExited) { "simulator exited early with code $($simulator.ExitCode)" }
  Stop-Process -Id $simulator.Id, $server.Id -Force -ErrorAction SilentlyContinue
  Copy-Item "$Sim/SpaceXpanse.log" $Out -ErrorAction SilentlyContinue
}
exit $code
