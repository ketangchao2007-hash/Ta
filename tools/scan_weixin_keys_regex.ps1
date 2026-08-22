$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class WinMemRx {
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
    $info = New-Object 'WinMemRx+MEMORY_BASIC_INFORMATION'
    while ($true) {
        $result = [WinMemRx]::VirtualQueryEx($ProcessHandle, $address, [ref]$info, [uint32]200)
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

function Scan-Chunk {
    param([byte[]]$Chunk, [long]$BaseAddress)
    $text = [System.Text.Encoding]::ASCII.GetString($Chunk)
    $regex = [regex]"x'[0-9a-fA-F]{96,}"
    foreach ($m in $regex.Matches($text)) {
        $hex = $m.Value.Substring(2)
        if ($hex.Length -lt 96) { continue }
        $key = $hex.Substring(0, 64)
        $salt = $hex.Substring(64, 32)
        $addr = $BaseAddress + [long]$m.Index
        [PSCustomObject]@{
            Key = $key.ToLowerInvariant()
            Salt = $salt.ToLowerInvariant()
            Address = $addr
        }
    }
}

$outFile = Join-Path $env:TEMP 'weixin_key_candidates_regex.txt'
$results = [System.Collections.Generic.List[object]]::new()
$pids = @()
if ($args.Count -gt 0) {
    $pids = @([int]$args[0])
} else {
    $pids = @(Get-Process Weixin -ErrorAction SilentlyContinue | Where-Object { $_.Id -eq 27504 } | Select-Object -ExpandProperty Id)
    if ($pids.Count -eq 0) {
        $pids = @(Get-Process Weixin -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    }
}

foreach ($pidValue in $pids) {
    $handle = [WinMemRx]::OpenProcess(0x0418, $false, $pidValue)
    if ($handle -eq [IntPtr]::Zero) {
        Write-Output ("PID {0}: OpenProcess failed ({1})" -f $pidValue, [Runtime.InteropServices.Marshal]::GetLastWin32Error())
        continue
    }
    try {
        $regions = Get-ReadableRegions -ProcessHandle $handle
        $scanned = [long]0
        foreach ($region in $regions) {
            $offset = [long]0
            $carry = [byte[]]@()
            while ($offset -lt $region.Size) {
                $remaining = $region.Size - $offset
                $readSize = [int][Math]::Min($remaining, 16MB)
                $buffer = New-Object byte[] $readSize
                $read = 0
                $ok = [WinMemRx]::ReadProcessMemory($handle, [IntPtr]($region.Address + $offset), $buffer, $readSize, [ref]$read)
                if (-not $ok -or $read -le 0) { break }
                $scanned += $read
                $chunk = $buffer
                if ($read -lt $readSize) { [Array]::Resize([ref]$chunk, $read) }
                if ($carry.Length -gt 0) {
                    $combined = New-Object byte[] ($carry.Length + $chunk.Length)
                    [Array]::Copy($carry, 0, $combined, 0, $carry.Length)
                    [Array]::Copy($chunk, 0, $combined, $carry.Length, $chunk.Length)
                    $chunk = $combined
                }
                foreach ($hit in (Scan-Chunk -Chunk $chunk -BaseAddress ($region.Address + $offset - $carry.Length))) {
                    $results.Add($hit)
                }
                if ($read -ge 128) {
                    $carry = New-Object byte[] 128
                    [Array]::Copy($chunk, $chunk.Length - 128, $carry, 0, 128)
                } else {
                    $carry = [byte[]]@()
                }
                $offset += $read
                if ($read -lt $readSize) { break }
            }
        }
        Write-Output ("PID {0}: regions={1}, scannedBytes={2}, regexCandidates={3}" -f $pidValue, $regions.Count, $scanned, $results.Count)
    }
    finally {
        [void][WinMemRx]::CloseHandle($handle)
    }
}

$seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$lines = [System.Collections.Generic.List[string]]::new()
foreach ($r in $results) {
    $pair = $r.Key + '|' + $r.Salt
    if ($seen.Add($pair)) {
        $lines.Add(("{0}|{1}" -f $pair, $r.Address))
    }
}
$lines | Set-Content -LiteralPath $outFile -Encoding ascii
Write-Output ("WROTE {0} total={1}" -f $outFile, $lines.Count)
