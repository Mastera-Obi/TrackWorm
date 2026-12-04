param([Parameter(Mandatory=$true)][string]$Cache)

$ErrorActionPreference = 'Stop'
# Evergreen bootstrapper 1.3.323.19. The Microsoft redirect supplies the same
# bootstrapper while current. The pinned CDN URL keeps this release reproducible.
$url = 'https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/7f8d8b9e-ec50-49d5-8c71-dd24b007cb3e/MicrosoftEdgeWebview2Setup.exe'
$expected = '10FD2720374297D03886C70BB3EF26DCDF985D55B30EF885DA05233037FA0375'
$folder = [IO.Directory]::CreateDirectory([IO.Path]::GetFullPath($Cache)).FullName
$path = Join-Path $folder 'MicrosoftEdgeWebView2Setup.exe'
function Confirm-Bootstrapper([string]$File) {
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $expected) {
        throw 'Unexpected WebView2 bootstrapper SHA-256.'
    }
    $signature = Get-AuthenticodeSignature -LiteralPath $File
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.GetNameInfo('SimpleName', $false) -ne 'Microsoft Corporation') {
        throw 'The WebView2 bootstrapper must carry a valid Microsoft Authenticode signature.'
    }
}
if (!(Test-Path -LiteralPath $path) -or (Get-FileHash -LiteralPath $path).Hash -ne $expected) {
    $partial = Join-Path $folder ('webview-' + [Guid]::NewGuid().ToString('N') + '.exe')
    try {
        Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $partial -TimeoutSec 90
        Confirm-Bootstrapper $partial
        Move-Item -LiteralPath $partial -Destination $path -Force
    }
    finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    }
}
Confirm-Bootstrapper $path
Write-Output $path
