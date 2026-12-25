if (!(Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Error 'Python 3.10 or newer is required.'
    exit 1
}
& python "$PSScriptRoot/dev.py" @args
exit $LASTEXITCODE
