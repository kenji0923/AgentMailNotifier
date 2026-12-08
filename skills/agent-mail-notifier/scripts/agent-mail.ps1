# Both Windows PowerShell 5.1 and PowerShell 7 pass the arguments through.
$script = Join-Path $PSScriptRoot 'notifier.py'
if ($env:VIRTUAL_ENV -and (Get-Command python -CommandType Application -ErrorAction SilentlyContinue)) {
    & python $script @args
} elseif (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
    & py -3 $script @args
} elseif (Get-Command python3 -CommandType Application -ErrorAction SilentlyContinue) {
    & python3 $script @args
} elseif (Get-Command python -CommandType Application -ErrorAction SilentlyContinue) {
    & python $script @args
} else {
    Write-Error 'Python 3.9 or later is required.'
    exit 127
}
exit $LASTEXITCODE
