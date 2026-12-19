param([switch]$CreateKey,[string]$SigningPython='python',[string]$Key='')
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
if(!$Key){$Key=Join-Path $PSScriptRoot 'publisher\release-signing.pem'}
if($CreateKey){
    & $SigningPython setup\signing.py create --key $Key
    if($LASTEXITCODE){throw 'Publisher key creation failed'}
}
& .\build.ps1
$fx="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
& "$fx\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /out:COS-Setup.exe /win32icon:desktop\app.ico /resource:setup\public.xml,public.xml /r:System.IO.Compression.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll /r:System.Drawing.dll setup\Setup.cs .\work\version.cs
if($LASTEXITCODE){throw 'Setup build failed'}
$release=(& .\runtime\python\python.exe -B -c "import sys;sys.path.insert(0,'core');import app_config;print(app_config.VERSION)").Trim()
if($release -notmatch '^[0-9]+[.][0-9]+[.][0-9]+$'){throw 'Version missing'}
if($release -ne (Get-Content -LiteralPath release.txt -Raw).Trim()){throw "Release metadata mismatch"}
$packet=Join-Path $PSScriptRoot 'COS-SYNC.cosupdate'
$ms=[IO.MemoryStream]::new()
$zip=[IO.Compression.ZipArchive]::new($ms,[IO.Compression.ZipArchiveMode]::Create,$true)
try{
    $files=@(Get-Item COS-SYNC.exe,COS-Setup.exe,release.txt,core\*.py) + @(Get-ChildItem runtime -Recurse -File | Where-Object { !$_.FullName.StartsWith("$PSScriptRoot\runtime\linux\", [StringComparison]::OrdinalIgnoreCase) })
    foreach($file in $files){
        $name=$file.FullName.Substring($PSScriptRoot.Length+1).Replace('\','/')
        if($name -match '__pycache__|\.pyc$'){continue}
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip,$file.FullName,$name,[IO.Compression.CompressionLevel]::Fastest) | Out-Null
    }
}finally{$zip.Dispose()}
$unsigned=Join-Path $PSScriptRoot 'work\payload.zip'
[IO.File]::WriteAllBytes($unsigned,$ms.ToArray())
$ms.Dispose()
& $SigningPython setup\signing.py sign --key $Key --input $unsigned --output $packet
if($LASTEXITCODE){throw 'Payload signing failed'}
$check=Start-Process .\COS-Setup.exe -ArgumentList '--verify COS-SYNC.cosupdate' -WindowStyle Hidden -PassThru -Wait
if($check.ExitCode){throw 'Signature verification failed'}
$dist=Join-Path $PSScriptRoot 'work\dist'
New-Item -ItemType Directory -Force $dist | Out-Null
$installer=Join-Path $dist "COS-SYNC-$release-Windows-x64-Setup.exe"
# The inner installer/uninstaller is part of the signed payload. The release
# executable embeds that immutable payload and needs no adjacent files.
& "$fx\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/out:$installer" /win32icon:desktop\app.ico /resource:setup\public.xml,public.xml "/resource:$packet,payload" /r:System.IO.Compression.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll /r:System.Drawing.dll setup\Setup.cs .\work\version.cs
if($LASTEXITCODE){throw 'Standalone installer build failed'}
$check=Start-Process $installer -ArgumentList '--verify-embedded' -WindowStyle Hidden -PassThru -Wait
if($check.ExitCode){throw 'Embedded payload signature verification failed'}
Write-Output "Verified COS-SYNC $release · $installer"
