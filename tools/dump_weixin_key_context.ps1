$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class WinMemCtx {
    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, int dwProcessId);

    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern int VirtualQueryEx(IntPtr hProcess, IntPtr lpAddress, out MEMORY_BASIC_INFORMATION lpBuffer, uint dwLength);

    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern bool ReadProcessMemory(IntPtr hProcess, IntPtr lpBaseAddress, byte[] lpBuffer, int dwSize, out int lpNumberOfBytesRead);

    [StructLayout(LayoutKind.Sequential)]
    public struct MEMORY_BASIC_INFORMATION {
        public IntPtr BaseAddress;
        public IntPtr AllocationBase;
        public uint AllocationProtect;
        public IntPtr RegionSize;
        public uint State;
        public uint Protect;
        public uint Type;
    }
}
'@

function Get-ReadableRegions {
    param([IntPtr]$ProcessHandle, [long]$MaxRegions = 100000)
    $regions = [System.Collections.Generic.List[object]]::new()
    $address = [IntPtr]::Zero
    $info = New-Object 'WinMemCtx+MEMORY_BASIC_INFORMATION'
    while ($true) {
        $result = [WinMemCtx]::VirtualQueryEx($ProcessHandle, $address, [ref]$info, [uint32]200)
        if ($result -eq 0) { break }
        if ($info.State -eq 0x1000 -and ($info.Protect -band 0x66) -gt 0 -and $info.RegionSize.ToInt64() -gt 0) {
            $regions.Add([PSCustomObject]@{
                Address = [long]$info.BaseAddress
                Size = [long]$info.RegionSize
            })
            if ($regions.Count -ge $MaxRegions) { break }
        }
        $next = [long]$info.BaseAddress + [long]$info.RegionSize
        if ($next -le [long]$address) { break }
        $address = [IntPtr]$next
    }
    return $regions
}

$needles = @(
    'f9f5e7fcd49911142828715924576f2c0c7381f8daae8a885a4786be81e28a8f',
    '5cc249d4f61dfb3b40ba104e0966c346d518ee7cef7b8b194317c9cdd373572d'
)
$outLines = [System.Collections.Generic.List[string]]::new()
$pids = @(Get-Process Weixin -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
foreach ($pidValue in $pids) {
    $handle = [WinMemCtx]::OpenProcess(0x0418, $false, $pidValue)
    if ($handle -eq [IntPtr]::Zero) {
        $outLines.Add("PID $pidValue OpenProcess failed")
        continue
    }
    try {
        $regions = Get-ReadableRegions -ProcessHandle $handle
        foreach ($region in $regions) {
            $size = [Math]::Min($region.Size, 32MB)
            $buffer = New-Object byte[] $size
            $read = 0
            $ok = [WinMemCtx]::ReadProcessMemory($handle, [IntPtr]$region.Address, $buffer, $size, [ref]$read)
            if (-not $ok -or $read -le 0) { continue }
            $chunk = $buffer
            if ($read -lt $size) { [Array]::Resize([ref]$chunk, $read) }
            $text = [System.Text.Encoding]::ASCII.GetString($chunk)
            foreach ($needle in $needles) {
                $pos = $text.IndexOf($needle, [System.StringComparison]::OrdinalIgnoreCase)
                while ($pos -ge 0) {
                    $start = [Math]::Max(0, $pos - 128)
                    $len = [Math]::Min($chunk.Length - $start, 512)
                    $hex = [BitConverter]::ToString($chunk, $start, $len).Replace('-', '')
                    $addr = [long]$region.Address + [long]$start
                    $outLines.Add(("PID {0} ADDR 0x{1:X} HEX {2}" -f $pidValue, $addr, $hex))
                    $outLines.Add("  ASCII {0}" -f [System.Text.Encoding]::ASCII.GetString($chunk, $start, $len))
                    $pos = $text.IndexOf($needle, $pos + 1, [System.StringComparison]::OrdinalIgnoreCase)
                }
            }
        }
    }
    finally {
        [void][WinMemCtx]::CloseHandle($handle)
    }
}

$outFile = Join-Path $env:TEMP 'weixin_key_contexts.txt'
$outLines | Set-Content -LiteralPath $outFile -Encoding utf8
Write-Output ("WROTE {0} lines={1}" -f $outFile, $outLines.Count)
