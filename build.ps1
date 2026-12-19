$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$fx = "$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$release=(Get-Content -LiteralPath release.txt -Raw).Trim()
if($release -notmatch '^[0-9]+[.][0-9]+[.][0-9]+$'){throw 'Version missing'}
New-Item -ItemType Directory -Force work | Out-Null
$metadata=Join-Path $PSScriptRoot 'work\version.cs'
@"
using System.Reflection;
[assembly: AssemblyVersion("$release.0")]
[assembly: AssemblyFileVersion("$release.0")]
[assembly: AssemblyProduct("COS-SYNC")]
[assembly: AssemblyTitle("COS-SYNC")]
"@ | Set-Content -LiteralPath $metadata -Encoding UTF8
$refs = @('System.dll','System.Core.dll','System.Xml.dll','System.Drawing.dll','System.Windows.Forms.dll','System.Web.Extensions.dll','System.Xaml.dll','WPF\WindowsBase.dll','WPF\PresentationCore.dll','WPF\PresentationFramework.dll') | ForEach-Object { "/r:$fx\$_" }
& "$fx\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /out:COS-SYNC.exe /win32icon:desktop\app.ico /resource:desktop\Main.xaml,Main.xaml @refs desktop\*.cs $metadata
if ($LASTEXITCODE) { throw 'Build failed' }
