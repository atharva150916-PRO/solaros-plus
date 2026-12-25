# Compatible with Windows 7 / Windows PowerShell 2.0 and Windows 10.
param([string]$PartsDirectory = "")
$ErrorActionPreference = "Stop"
$ExpectedIso = "SolarOS-Plus-0.2.0-preview-amd64.iso"
$ManifestName = "SolarOS-Plus-0.2.0-preview-amd64.manifest.txt"
$ScriptFolder = Split-Path -Parent $MyInvocation.MyCommand.Path

function Get-Sha256([string]$Path) {
    $stream = $null
    $algorithm = $null
    try {
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
        $algorithm = [System.Security.Cryptography.SHA256]::Create()
        return ([System.BitConverter]::ToString($algorithm.ComputeHash($stream))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        if ($stream -ne $null) { $stream.Close() }
        # HashAlgorithm exposes Clear() on .NET 2.0/3.5; IDisposable.Dispose
        # is not a public method there. Clear() performs the same cleanup.
        if ($algorithm -ne $null) { $algorithm.Clear() }
    }
}

function Read-PositiveSize([string]$Value, [string]$Description) {
    [long]$number = 0
    if (($Value -notmatch '^[1-9][0-9]*$') -or (-not [long]::TryParse($Value, [ref]$number)) -or ($number -le 0)) {
        throw "Invalid byte size in manifest: $Description"
    }
    return $number
}

function Invoke-Join {
    $manifest = [System.IO.Path]::Combine($ScriptFolder, $ManifestName)
    if (-not [System.IO.File]::Exists($manifest)) {
        throw "Manifest not found: $manifest . Extract every file from the joiner ZIP into a normal folder first."
    }
    if ((New-Object System.IO.FileInfo -ArgumentList $manifest).Length -gt 1048576) {
        throw "Manifest is unexpectedly large: $manifest"
    }
    $lines = [System.IO.File]::ReadAllLines($manifest)
    if (($lines.Length -lt 3) -or ($lines[0] -cne 'SOLAROS-ISO-PARTS 1')) {
        throw "Invalid manifest header: $manifest"
    }
    $iso = [System.Text.RegularExpressions.Regex]::Split($lines[1].Trim(), '[ \t]+')
    if (($iso.Length -ne 4) -or ($iso[0] -cne 'ISO') -or ($iso[1] -cne $ExpectedIso) -or ($iso[3] -notmatch '^[0-9a-fA-F]{64}$')) {
        throw "Invalid ISO record in manifest: $manifest"
    }
    [long]$isoSize = Read-PositiveSize $iso[2] 'ISO'
    $isoHash = $iso[3].ToLowerInvariant()
    $parts = New-Object System.Collections.ArrayList
    [long]$sum = 0
    for ($lineNumber = 2; $lineNumber -lt $lines.Length; $lineNumber++) {
        $fields = [System.Text.RegularExpressions.Regex]::Split($lines[$lineNumber].Trim(), '[ \t]+')
        $expectedName = '{0}.part{1:000}' -f $ExpectedIso, ($lineNumber - 1)
        if (($lineNumber -gt 1000) -or ($fields.Length -ne 4) -or ($fields[0] -cne 'PART') -or ($fields[1] -cne $expectedName) -or ($fields[3] -notmatch '^[0-9a-fA-F]{64}$')) {
            throw "Invalid, duplicate or out-of-order PART record at line $($lineNumber + 1) in $manifest"
        }
        [long]$size = Read-PositiveSize $fields[2] $fields[1]
        if ($size -gt ($isoSize - $sum)) { throw "Part sizes exceed the ISO byte size in $manifest" }
        $sum += $size
        [void]$parts.Add(@{ Name = $fields[1]; Size = $size; Hash = $fields[3].ToLowerInvariant() })
    }
    if (($parts.Count -eq 0) -or ($sum -ne $isoSize)) { throw "Part sizes do not match the ISO byte size in $manifest" }

    $candidates = New-Object System.Collections.ArrayList
    if (-not [string]::IsNullOrEmpty($PartsDirectory)) {
        [void]$candidates.Add([System.IO.Path]::GetFullPath($PartsDirectory))
    }
    else {
        [void]$candidates.Add($ScriptFolder)
        [void]$candidates.Add((Split-Path -Parent $ScriptFolder))
        if (-not [string]::IsNullOrEmpty($env:USERPROFILE)) {
            [void]$candidates.Add([System.IO.Path]::Combine($env:USERPROFILE, 'Downloads'))
        }
    }
    $folder = $null
    $checked = New-Object System.Collections.ArrayList
    $seen = @{}
    foreach ($candidate in $candidates) {
        $candidate = [System.IO.Path]::GetFullPath($candidate)
        $key = $candidate.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $missing = New-Object System.Collections.ArrayList
        foreach ($part in $parts) {
            if (-not [System.IO.File]::Exists([System.IO.Path]::Combine($candidate, $part.Name))) {
                [void]$missing.Add($part.Name)
            }
        }
        if (($missing.Count -eq 0) -and [System.IO.Directory]::Exists($candidate)) {
            $folder = $candidate
            break
        }
        [void]$checked.Add($candidate + ' (missing ' + $missing.Count + ' parts)')
    }
    if ($folder -eq $null) {
        throw ("No complete set of the " + $parts.Count + " manifest parts was found. Put ALL parts together in one folder. Checked:`r`n" + [string]::Join("`r`n", [string[]]$checked.ToArray()))
    }
    $outputPath = [System.IO.Path]::Combine($folder, $ExpectedIso)
    if ([System.IO.File]::Exists($outputPath) -or [System.IO.Directory]::Exists($outputPath)) {
        throw "Output already exists and will not be overwritten: $outputPath"
    }
    Write-Host ('Parts folder: ' + $folder)
    Write-Host ('Output ISO: ' + $outputPath)
    Write-Host ('Checking ' + $parts.Count + ' parts before creating the ISO...')
    $index = 0
    foreach ($part in $parts) {
        $index++
        $partPath = [System.IO.Path]::Combine($folder, $part.Name)
        Write-Host ('Checking {0}/{1}: {2}' -f $index, $parts.Count, $part.Name)
        $info = New-Object System.IO.FileInfo -ArgumentList $partPath
        if ($info.Length -ne $part.Size) {
            throw "Wrong size: $partPath . Expected $($part.Size) bytes; found $($info.Length). Download this part again."
        }
        if ((Get-Sha256 $partPath) -cne $part.Hash) {
            throw "SHA256 mismatch: $partPath . Download this part again. No ISO was created."
        }
    }
    # A second ISO-sized amount of free space is needed in the parts folder.
    $drive = $null
    try { $drive = New-Object System.IO.DriveInfo -ArgumentList ([System.IO.Path]::GetPathRoot($folder)) }
    catch { $drive = $null }
    if (($drive -ne $null) -and $drive.IsReady -and ($drive.AvailableFreeSpace -lt ($isoSize + 1048576))) {
        throw "Not enough free space in $folder . The joined ISO needs $isoSize additional bytes."
    }

    $temporaryPath = [System.IO.Path]::Combine($folder, $ExpectedIso + '.joining.' + [System.Guid]::NewGuid().ToString('N') + '.tmp')
    $destination = $null
    try {
        $destination = [System.IO.File]::Open($temporaryPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        $buffer = New-Object byte[] 1048576
        foreach ($part in $parts) {
            Write-Host ('Joining ' + $part.Name)
            $source = $null
            try {
                $partPath = [System.IO.Path]::Combine($folder, $part.Name)
                $source = [System.IO.File]::Open($partPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
                if ($source.Length -ne $part.Size) { throw "Part changed while joining: $partPath" }
                while (($count = $source.Read($buffer, 0, $buffer.Length)) -gt 0) {
                    $destination.Write($buffer, 0, $count)
                }
            }
            finally { if ($source -ne $null) { $source.Close() } }
        }
        $destination.Flush()
        $destination.Close()
        $destination = $null
        Write-Host 'Checking the completed ISO SHA256...'
        $finalInfo = New-Object System.IO.FileInfo -ArgumentList $temporaryPath
        if (($finalInfo.Length -ne $isoSize) -or ((Get-Sha256 $temporaryPath) -cne $isoHash)) {
            throw "The joined ISO does not match the manifest. Temporary output will be removed from $folder ."
        }
        # File.Move refuses an existing destination, including a racing writer.
        [System.IO.File]::Move($temporaryPath, $outputPath)
        $temporaryPath = $null
        Write-Host ('SUCCESS: ' + $outputPath)
        Write-Host ('Verified SHA256: ' + $isoHash)
        Write-Host 'Keep the parts until you have copied or tested the ISO successfully.'
    }
    finally {
        if ($destination -ne $null) { $destination.Close() }
        if (($temporaryPath -ne $null) -and [System.IO.File]::Exists($temporaryPath)) {
            [System.IO.File]::Delete($temporaryPath)
        }
    }
}

try { Invoke-Join; exit 0 }
catch { Write-Host ('ERROR: ' + $_.Exception.Message) -ForegroundColor Red; exit 1 }
