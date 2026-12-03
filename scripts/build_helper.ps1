# Builds the Discord process-loopback capture helper into .\bin\
# Requires the .NET 8 SDK (https://dotnet.microsoft.com/download/dotnet/8.0)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
dotnet publish "$root\helper\DiscordAudioCapture" -c Release -o "$root\bin" --nologo
Write-Host "Built $root\bin\DiscordAudioCapture.exe"
