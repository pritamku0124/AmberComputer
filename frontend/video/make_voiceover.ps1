# Speaks the narration into WAV files with Windows' built-in voice. Two narrations:
#   promo (default):  voiceover.json       -> video-out\vo\<scene>_<n>.wav
#   5-minute demo:    -Config demo_voiceover.json -Out demo-vo  -> video-out\demo-vo\<id>.wav
# To use your own voice instead: record each line and save it under the same file name (any WAV format).
param([string]$Config = "voiceover.json", [string]$Out = "vo", [string]$Dir = $PSScriptRoot)
Add-Type -AssemblyName System.Speech
$cfg = Get-Content (Join-Path $Dir $Config) -Raw | ConvertFrom-Json
$Vo = Join-Path $Dir "..\..\video-out\$Out"
New-Item -ItemType Directory -Force $Vo | Out-Null
Remove-Item (Join-Path $Vo "*.wav") -ErrorAction SilentlyContinue

function Save-Speech([string]$Text, [string]$File) {
  $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $s.SelectVoice($cfg.voice); $s.Rate = $cfg.rate
  $s.SetOutputToWaveFile((Join-Path $Vo $File))
  $s.Speak($Text); $s.Dispose()
}

if ($cfg.lines) {  # demo: one file per named line
  foreach ($p in $cfg.lines.PSObject.Properties) { Save-Speech ([string]$p.Value) "$($p.Name).wav" }
} else {           # promo: one file per cue, numbered within its scene
  foreach ($p in $cfg.scenes.PSObject.Properties) {
    $n = 0
    foreach ($cue in $p.Value) { Save-Speech ([string]$cue[1]) "$($p.Name)_$n.wav"; $n++ }
  }
}
