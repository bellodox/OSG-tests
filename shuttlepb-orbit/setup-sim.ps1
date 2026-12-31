# Fetch the released simulator v0.1.6a, supply its missing DLLs, build the OrbitCrew plugin.
$ErrorActionPreference = 'Stop'
curl.exe -sSfL -o outer.zip https://github.com/SpaceXpanse/Metaverse/releases/download/v0.1.6a/SpaceXpanse-x64.zip
if ((Get-FileHash outer.zip -Algorithm SHA256).Hash.ToLower() -ne '1027ac596aba5c58ef11bbd64782b638735e47f9edc68db55d94783d5b0fcc12') { throw "release hash mismatch" }
Expand-Archive outer.zip outer
Expand-Archive outer/SpaceXpanse-x64.zip sim
choco install vcredist2010 -y --no-progress
if ($LASTEXITCODE) { exit 1 }
$vs = & "${env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe" -latest -property installationPath
$crt = Get-ChildItem "$vs/VC/Redist/MSVC/*/debug_nonredist/x64/Microsoft.VC14*.DebugCRT/*.dll"
$ucrt = Get-ChildItem "${env:ProgramFiles(x86)}/Windows Kits/10/bin/*/x64/ucrt/ucrtbased.dll" | Select-Object -Last 1
& "$env:VCPKG_INSTALLATION_ROOT/vcpkg.exe" install curl:x64-windows --clean-after-build
if ($LASTEXITCODE) { exit 1 }
$curl = Get-ChildItem "$env:VCPKG_INSTALLATION_ROOT/installed/x64-windows/debug/bin/*.dll"
foreach ($d in 'sim', 'sim/Modules/Server') { @($crt) + @($ucrt) + @($curl) | Copy-Item -Destination $d }
cmake -S "$PSScriptRoot/plugin" -B build -A x64 -DSDK_DIR="$pwd/sim/SpaceXpansesdk" -DOSGSIM="$pwd/osgsim"
cmake --build build --config Release
if ($LASTEXITCODE) { exit 1 }
Get-ChildItem build -Recurse -Filter OrbitCrew.dll | Copy-Item -Destination sim/Modules/Plugin
