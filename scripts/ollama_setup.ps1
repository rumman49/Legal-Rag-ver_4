# Production Ollama configuration for this machine (RTX 2000 Ada 8 GB, 32 GB RAM, Windows).
# Sets USER-level environment variables read by the Ollama server. Restart Ollama afterwards (tray icon -> Quit, relaunch).
#   -Mode shared      one resident model for every agent (default)
#   -Mode individual  two resident models (e.g. analysis model + small model for the rest)
param([ValidateSet("shared","individual")][string]$Mode = "shared", [switch]$Revert)

$vars = [ordered]@{
  OLLAMA_NO_CLOUD         = "1"       # no cloud models / web search; local inference only
  OLLAMA_NUM_PARALLEL     = "1"       # agents run one LLM call at a time; parallel slots multiply KV-cache VRAM
  OLLAMA_MAX_LOADED_MODELS= $(if ($Mode -eq "individual") { "2" } else { "1" })
  OLLAMA_FLASH_ATTENTION  = "1"       # lower KV-cache memory, faster prompt eval
  OLLAMA_KV_CACHE_TYPE    = "q8_0"    # halves KV-cache VRAM versus f16 with negligible quality loss
  OLLAMA_KEEP_ALIVE       = "10m"
}
foreach ($k in $vars.Keys) {
  if ($Revert) { [Environment]::SetEnvironmentVariable($k, $null, "User"); "unset $k" }
  else { [Environment]::SetEnvironmentVariable($k, $vars[$k], "User"); "set $k=$($vars[$k])" }
}
"Restart Ollama for the change to take effect. Verify with: ollama ps ; Get-Content `$env:LOCALAPPDATA\Ollama\server.log -Tail 40"
