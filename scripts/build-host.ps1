$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { throw 'Windows .NET Framework C# compiler is required' }
$build = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $build | Out-Null
$out = Join-Path $build 'Host.exe'
& $csc /nologo /target:winexe /optimize+ /reference:System.Web.Extensions.dll "/out:$out" (Join-Path $root 'src\native-host\Host.cs')
if ($LASTEXITCODE -ne 0) { throw 'Native host compilation failed' }
Get-Item -LiteralPath $out | Select-Object Name, Length
