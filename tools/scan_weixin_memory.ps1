$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class WinMem {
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
    $regionSize = [UIntPtr]::new([uint32]200)
    $info = New-Object 'WinMem+MEMORY_BASIC_INFORMATION'
    while ($true) {
        $result = [WinMem]::VirtualQueryEx($ProcessHandle, $address, [ref]$info, [uint32]200)
        if ($result -eq 0) { break }
        if ($info.State -eq 0x1000 -and ($info.Protect -band 0x66) -gt 0 -and $info.RegionSize.ToInt64() -gt 0) {
            $regions.Add([PSCustomObject]@{
                Address = [long]$info.BaseAddress
                Size = [long]$info.RegionSize
                Protect = $info.Protect
                Type = $info.Type
            })
            if ($regions.Count -ge $MaxRegions) { break }
        }
        $next = [long]$info.BaseAddress + [long]$info.RegionSize
        if ($next -le [long]$address) { break }
        $address = [IntPtr]$next
    }
    return $regions
}

function Search-AsciiHexKey {
    param([byte[]]$Bytes)
    # Search for x' followed by 64 hex chars.
    if ($null -eq $Bytes -or $Bytes.Length -lt 66) { return @() }
    $found = [System.Collections.Generic.List[string]]::new()
    for ($i = 0; $i -le $Bytes.Length - 66; $i++) {
        if ($Bytes[$i] -eq 0x78 -and $Bytes[$i+1] -eq 0x27) {
            $ok = $true
            for ($j = 0; $j -lt 64; $j++) {
                $b = $Bytes[$i+2+$j]
                if (-not (($b -ge 0x30 -and $b -le 0x39) -or ($b -ge 0x61 -and $b -le 0x66) -or ($b -ge 0x41 -and $b -le 0x46))) {
                    $ok = $false
                    break
                }
            }
            if ($ok) {
                $found.Add([System.Text.Encoding]::ASCII.GetString($Bytes, $i, 66))
            }
        }
    }
    return $found
}

$pids = @(Get-Process Weixin -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
foreach ($pidValue in $pids) {
    $handle = [WinMem]::OpenProcess(0x0418, $false, $pidValue)
    if ($handle -eq [IntPtr]::Zero) {
        Write-Output ("PID {0}: OpenProcess failed ({1})" -f $pidValue, [Runtime.InteropServices.Marshal]::GetLastWin32Error())
        continue
    }
    try {
        $regions = Get-ReadableRegions -ProcessHandle $handle
        $candidates = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
        $scanned = 0
        foreach ($region in $regions) {
            $size = [Math]::Min($region.Size, 32MB)
            $buffer = New-Object byte[] $size
            $read = 0
            $ok = [WinMem]::ReadProcessMemory($handle, [IntPtr]$region.Address, $buffer, $size, [ref]$read)
            if ($ok -and $read -gt 0) {
                $scanned += $read
                $chunk = $buffer
                if ($read -lt $size) { [Array]::Resize([ref]$chunk, $read) }
                foreach ($hit in (Search-AsciiHexKey -Bytes $chunk)) {
                    [void]$candidates.Add($hit)
                }
            }
        }
        Write-Output ("PID {0}: regions={1}, scannedBytes={2}, candidates={3}" -f $pidValue, $regions.Count, $scanned, $candidates.Count)
        $candidates | Select-Object -First 20 | ForEach-Object { Write-Output ("  " + $_) }
    }
    finally {
        [void][WinMem]::CloseHandle($handle)
    }
}
