# Start the model server, the simulator and the crew. Stops when orbit is reached or time is up.
param([string]$Sim, [string]$Llama, [string]$Model, [string]$Multi, [string]$Compute,
      [string]$Data, [string]$Out, [string]$Run, [double]$Minutes = 10, [string]$Goal = "earth-orbit")
$ErrorActionPreference = 'Stop'
$began = Get-Date
$both = $Goal -eq "both"            # pad to orbit, then from that orbit to the Moon
if ($both) { $Goal = "earth-orbit" }
New-Item -ItemType Directory -Force $Out, $Data, "$Out/io" | Out-Null
$Out = (Resolve-Path $Out).Path; $Sim = (Resolve-Path $Sim).Path
Copy-Item "$PSScriptRoot/orbit.scn" "$Sim/Scenarios/"
# "start date MJD <day>" in the trigger file: the same scenario on another date, so the Moon stands elsewhere
if ((Get-Content "$PSScriptRoot/trigger" -Raw) -match 'start date MJD (\d+(\.\d+)?)') {
  (Get-Content "$Sim/Scenarios/orbit.scn") -replace 'Date MJD [\d.]+', "Date MJD $($Matches[1])" | Set-Content "$Sim/Scenarios/orbit.scn"
}
"Scenario: $((Select-String 'Date MJD' "$Sim/Scenarios/orbit.scn").Line.Trim())"
$env:ORBIT_RUN = $Run
$aim = (Get-Content "$PSScriptRoot/crew/goals.json" -Raw | ConvertFrom-Json).$Goal
if (-not $aim) { throw "no goal named $Goal in goals.json" }
$env:ORBIT_GOAL = $Goal; $env:ORBIT_TARGET = if ($both) { "Moon" } else { $aim.target }; $env:ORBIT_CEILING_KM = $aim.reset_above_km
$env:ORBIT_IO = "$Out/io"; $env:ORBIT_CMD_TIMEOUT = "1800"; $env:ORBIT_SAMPLE_S = "5"
# Physical cores or all threads: measure, then use the faster one.
$bench = (Get-ChildItem $Llama -Recurse -Filter llama-bench.exe | Select-Object -First 1).FullName
$threads = 2
try {
  $runs = & $bench -m $Model -t 2,4 -p 128 -n 24 -r 1 -o json 2>$null | ConvertFrom-Json
  $runs | ForEach-Object { "threads $($_.n_threads) read $($_.n_prompt) write $($_.n_gen): $($_.avg_ts) tokens/s" }
  $threads = ($runs | Where-Object n_gen -gt 0 | Sort-Object avg_ts -Descending)[0].n_threads
  $readers = ($runs | Where-Object n_gen -eq 0 | Sort-Object avg_ts -Descending)[0].n_threads
} catch { "llama-bench failed: $_" }
if (-not $readers) { $readers = $threads }
# One slot: on this CPU parallel replies gain almost nothing, and one slot reads the shared text once.
$server = Start-Process (Get-ChildItem $Llama -Recurse -Filter llama-server.exe | Select-Object -First 1).FullName `
  -ArgumentList "-m `"$Model`" --port 8080 -c 16384 -np 1 --jinja -t $threads -tb $readers --reasoning-budget 300" -PassThru `
  -RedirectStandardOutput "$Out/llama.out.txt" -RedirectStandardError "$Out/llama.err.txt"
$ready = $false
foreach ($i in 1..300) {
  try { Invoke-RestMethod http://127.0.0.1:8080/health | Out-Null; $ready = $true; break } catch { Start-Sleep 2 }
}
if (-not $ready) { throw "llama-server did not start" }
$simulator = Start-Process "$Sim/Modules/Server/SpaceXpanse.exe" -WorkingDirectory $Sim -PassThru `
  -ArgumentList "-s orbit -f 0.01 -p OrbitCrew"
try {
  $program = if ($Goal -eq "moon-orbit") { "depart.py" } else { "pilot.py" }
  $left = { [math]::Max(0, $Minutes - ((Get-Date) - $began).TotalMinutes) }   # both parts share the time
  python "$PSScriptRoot/crew/$program" --io "$Out/io" --out $Out --data $Data --multi $Multi --compute $Compute `
    --run $Run --minutes (& $left)
  $code = $LASTEXITCODE
  if ($both -and $code -eq 0 -and (Test-Path "$Out/reached.json")) {
    Copy-Item "$Out/summary.json" "$Out/summary-orbit.json"
    $env:ORBIT_GOAL = "moon-orbit"; $env:ORBIT_REACHED = "$Out/reached.json"
    "Orbit reached. Part 2, to the Moon, with $([math]::Round((& $left))) minutes left."
    python "$PSScriptRoot/crew/depart.py" --io "$Out/io" --out $Out --data $Data --multi $Multi --compute $Compute `
      --run $Run --minutes (& $left)
    $code = $LASTEXITCODE
  }
} finally {
  if ($simulator.HasExited) { "simulator exited early with code $($simulator.ExitCode)" }
  Stop-Process -Id $simulator.Id, $server.Id -Force -ErrorAction SilentlyContinue
  Copy-Item "$Sim/SpaceXpanse.log" $Out -ErrorAction SilentlyContinue
  # Replay files: copy Flights and Scenarios into the simulator folder, then open the Playback scenario.
  $replay = "$Out/replay"
  New-Item -ItemType Directory -Force "$replay/Flights", "$replay/Scenarios/Playback" | Out-Null
  # Hundreds of attempts: keep the recordings the pilot marked (best and orbit flights, newest last).
  foreach ($a in (Get-Content "$Out/keep_attempts.txt" -ErrorAction SilentlyContinue | Select-Object -Last 12)) {
    $n = "{0}-a{1:d3}" -f $Run, [int]$a
    Copy-Item "$Sim/Flights/$n" "$replay/Flights/" -Recurse -ErrorAction SilentlyContinue
    Copy-Item "$Sim/Scenarios/Playback/$n.scn" "$replay/Scenarios/Playback/" -ErrorAction SilentlyContinue
  }
  $last = (Get-Content "$Out/io/obs.json" -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json).attempt
  if ($last -and (Test-Path "$Sim/Flights/orbit")) {      # the attempt that was flying at the end
    $name = "{0}-a{1:d3}" -f $Run, [int]$last
    Copy-Item "$Sim/Flights/orbit" "$replay/Flights/$name" -Recurse
    Copy-Item "$Sim/Scenarios/Playback/orbit.scn" "$replay/Scenarios/Playback/$name.scn" -ErrorAction SilentlyContinue
  }
}
exit $code
