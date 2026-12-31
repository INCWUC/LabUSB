param([switch]$Test, [switch]$Preview)
$ErrorActionPreference = 'Stop'
$fx = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $fx 'csc.exe'
if (!(Test-Path -LiteralPath $csc)) { throw 'Microsoft .NET Framework 4.x (64-bit) compiler not found.' }
Push-Location $PSScriptRoot
try {
    $common = @('/nologo','/codepage:65001','/optimize+','/platform:anycpu',
        '/r:System.Xaml.dll','/r:System.Web.Extensions.dll',
        "/r:$fx\WPF\PresentationCore.dll","/r:$fx\WPF\PresentationFramework.dll",
        "/r:$fx\WPF\WindowsBase.dll",'/resource:Main.xaml,Main.xaml',
        'Main.cs','UsbIp.cs','Driver.cs','Refresh.cs','Discovery.cs','Reconnect.cs')
    & $csc '/target:winexe' '/out:LabUSB.exe' '/win32icon:LabUSB.ico' @common
    if ($LASTEXITCODE -ne 0) { throw 'LabUSB build failed.' }
    Write-Output "Built $PSScriptRoot\LabUSB.exe"
    if ($Test -or $Preview) {
        $binary = Join-Path $PSScriptRoot "LabUSB.Tests-$PID.exe"
        try {
            & $csc '/target:exe' '/main:LabUsb.TestSuite' "/out:$binary" @common 'Tests.cs'
            if ($LASTEXITCODE -ne 0) { throw 'Test build failed.' }
            if ($Preview) { & $binary '--preview' } else { & $binary }
            if ($LASTEXITCODE -ne 0) { throw 'LabUSB test failed.' }
        } finally {
            if (Test-Path -LiteralPath $binary) { Remove-Item -LiteralPath $binary -Force }
        }
    }
} finally {
    Pop-Location
}
