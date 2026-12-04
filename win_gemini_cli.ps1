param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$RemainingArgs
)

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
& uv run --no-dev --project $ProjectRoot win-gemini @RemainingArgs
