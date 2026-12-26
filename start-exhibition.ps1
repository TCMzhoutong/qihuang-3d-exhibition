param([int]$Port = 0)
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot "serve.py"
if ($Port -gt 0) {
    python $script $Port
} else {
    python $script
}
