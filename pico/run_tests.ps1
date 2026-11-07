# Run the CurrentMonitor Pico test suite on a standard Windows Python install.
# No Raspberry Pi hardware required – all MicroPython-specific modules are stubbed.
#
# Usage:
#   .\run_tests.ps1          # install deps + run all tests
#   .\run_tests.ps1 -v       # verbose output
#   .\run_tests.ps1 -k mux   # filter by keyword

param(
    [string]$Filter = "",
    [switch]$Verbose
)

Set-Location $PSScriptRoot

# Install test dependency
pip install pytest --quiet

$args = @("tests")
if ($Filter) { $args += "-k"; $args += $Filter }
if ($Verbose) { $args += "-v" } else { $args += "-v" }

pytest @args
