param([switch]$CreateKey)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
Add-Type -AssemblyName System.Security
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$private=Join-Path $PSScriptRoot 'publisher\signer.dpapi'
$public=Join-Path $PSScriptRoot 'setup\public.xml'
$crypto=[Security.Cryptography.RSACryptoServiceProvider]::new(3072,[Security.Cryptography.CspParameters]::new(24))
$crypto.PersistKeyInCsp=$false
$scope=[Security.Cryptography.DataProtectionScope]::CurrentUser
if($CreateKey){
    if((Test-Path $private) -or (Test-Path $public)){ throw 'Key already exists' }
    [IO.Directory]::CreateDirectory((Split-Path $private)) | Out-Null
    $secret=[Security.Cryptography.ProtectedData]::Protect($crypto.ExportCspBlob($true),$null,$scope)
    [IO.File]::WriteAllBytes($private,$secret)
    [IO.File]::WriteAllText($public,$crypto.ToXmlString($false))
}
$crypto.ImportCspBlob([Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($private),$null,$scope))
if($crypto.ToXmlString($false) -ne [IO.File]::ReadAllText($public)){throw 'Wrong publisher key'}
& .\build.ps1
$fx="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
& "$fx\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /out:COS-Setup.exe /win32icon:desktop\app.ico /resource:setup\public.xml,public.xml /r:System.IO.Compression.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll /r:System.Drawing.dll setup\Setup.cs
if($LASTEXITCODE){throw 'Setup build failed'}
$release=(& .\runtime\python\python.exe -B -c "import app_config;print(app_config.VERSION)").Trim()
if($release -notmatch '^\d+\.\d+\.\d+$'){throw 'Version missing'}
[IO.File]::WriteAllText("$PSScriptRoot\release.txt",$release)
$packet=Join-Path $PSScriptRoot 'COS-SYNC.cosupdate'
$ms=[IO.MemoryStream]::new()
$zip=[IO.Compression.ZipArchive]::new($ms,[IO.Compression.ZipArchiveMode]::Create,$true)
try{
    $files=@(Get-Item COS-SYNC.exe,COS-Setup.exe,release.txt,core\*.py) + @(Get-ChildItem runtime -Recurse -File)
    foreach($file in $files){
        $name=$file.FullName.Substring($PSScriptRoot.Length+1).Replace('\','/')
        if($name -match '__pycache__|\.pyc$'){continue}
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip,$file.FullName,$name,[IO.Compression.CompressionLevel]::Fastest) | Out-Null
    }
}finally{$zip.Dispose()}
$sha=[Security.Cryptography.SHA256]::Create()
$signature=$crypto.SignHash($sha.ComputeHash($ms.ToArray()),[Security.Cryptography.CryptoConfig]::MapNameToOID('SHA256'))
$ms.Write($signature,0,$signature.Length)
[IO.File]::WriteAllBytes($packet,$ms.ToArray())
$ms.Dispose()
$crypto.Dispose()
$check=Start-Process .\COS-Setup.exe -ArgumentList '--verify COS-SYNC.cosupdate' -WindowStyle Hidden -PassThru -Wait
if($check.ExitCode){throw 'Signature verification failed'}
Write-Output "Verified COS-SYNC $release"

