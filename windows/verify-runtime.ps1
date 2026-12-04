param([Parameter(Mandatory=$true)][string]$Package)

$ErrorActionPreference = 'Stop'
try {
    $signature = Get-AuthenticodeSignature -LiteralPath $Package
    $info = (Get-Item -LiteralPath $Package).VersionInfo
    if ($signature.Status -eq 'Valid' -and
        $signature.SignerCertificate.GetNameInfo('SimpleName', $false) -eq 'Microsoft Corporation' -and
        $info.OriginalFilename -eq 'MicrosoftEdgeUpdateSetup.exe' -and
        $info.ProductName -eq 'Microsoft Edge Update') {
        exit 0
    }
} catch { }
exit 1
