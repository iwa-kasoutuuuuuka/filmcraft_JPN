# Style-Bert-VITS2 (JP-Extra) pilot training for EVE The Lost One voices (P1 = p1_kyo, P2 = p2_all).
#
#   powershell -ExecutionPolicy Bypass -File tools\eve_lo\lo_sbv2_train.ps1 -Pilot p1_kyo [-Steps bert,style,train]
#
# Runs the engine's own scripts (AGPL-3.0, external process, from its install dir) on the dataset that
# lo_train_data.py wrote outside the repository. GPU steps: bert_gen, style_gen, train. One GPU job at a time:
# the script refuses to start while another process holds more than -MaxForeignMiB of VRAM.
# The engine reads config.yml from its root: it is backed up, replaced for the run and restored afterwards.
# Logs: <dataset>\<pilot>\run_<step>.log; status (every minute): -Status (default OUT\train\<p>\status.md).
param(
    [Parameter(Mandatory = $true)][ValidateSet("p1_kyo", "p1_ken", "p2_all")][string]$Pilot,
    [string[]]$Steps = @("bert", "style", "train"),
    [string]$Sbv2 = "G:\Gtemp\sbv2",
    [string]$Out = "G:\Gtemp\lostone_train",
    [string]$Publish = "E:\filmcraft_JPN\lostone_out\train",
    [string]$Status = "",
    [int]$KeepCkpts = 4,
    [int]$MaxForeignMiB = 2500,
    [switch]$AllowShared      # the user allowed sharing the GPU with another job: only the VRAM limit is checked
)
$ErrorActionPreference = "Stop"
$Steps = @($Steps | ForEach-Object { $_ -split "," } | ForEach-Object { $_.Trim() } | Where-Object { $_ })   # -File passes "a,b" as one string
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $Sbv2 ".venv\Scripts\python.exe"
$ds = Join-Path $Out "dataset\$Pilot"
$cfg = Join-Path $ds "config.json"
if (-not (Test-Path $cfg)) { throw "$cfg missing: run lo_train_data.py lists first" }
$short = @{ p1_kyo = "p1"; p1_ken = "p1_ken"; p2_all = "p2" }[$Pilot]
if (-not $Status) { $Status = Join-Path $Publish "$short\status.md" }
New-Item -ItemType Directory -Force (Split-Path $Status) | Out-Null
$model = "lo_$Pilot"
$dsFwd = $ds -replace '\\', '/'

function Assert-GpuFree {
    $used = (& nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits) -as [int]
    $apps = & nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader
    $busy = $apps | Where-Object { $_ -match "python" }
    if ($AllowShared) { $busy = $null }
    if ($used -gt $MaxForeignMiB -or $busy) {
        throw "GPU busy ($used MiB used; compute apps: $($busy -join '; ')). Wait and retry; never kill another job."
    }
}

$yml = Join-Path $Sbv2 "config.yml"
$bak = Join-Path $Sbv2 "config.yml.bak_lostone"
Copy-Item $yml $bak -Force
@"
model_name: $model
dataset_path: '$dsFwd'
resample: {in_dir: raw, out_dir: wavs, sampling_rate: 44100}
preprocess_text: {transcription_path: esd.list, cleaned_path: '', train_path: train.list, val_path: val.list, config_path: config.json, val_per_lang: 0, max_val_total: 12, clean: true}
bert_gen: {config_path: config.json, num_processes: 1, device: cuda, use_multi_device: false}
style_gen: {config_path: config.json, num_processes: 4, device: cuda}
train_ms:
  config_path: config.json
  env: {LOCAL_RANK: 0, MASTER_ADDR: localhost, MASTER_PORT: 10086, RANK: 0, WORLD_SIZE: 1}
  keep_ckpts: $KeepCkpts
  model_dir: models
  num_workers: 4
  spec_cache: true
webui: {config_path: config.json, debug: false, device: cuda, language_identification_library: langid, model: models/G_8000.pth, port: 7860, share: false}
server: {device: cuda, language: JP, limit: 100, origins: ['*'], port: 5000}
"@ | ForEach-Object { [IO.File]::WriteAllText($yml, $_, (New-Object Text.UTF8Encoding $false)) }

function Invoke-Py([string]$name, [string[]]$pyArgs) {
    # Start-Process: a warning on stderr is not a PowerShell error (Windows PowerShell 5.1 turns native stderr into
    # NativeCommandError under ErrorActionPreference Stop); logs stay UTF-8
    $p = Start-Process -FilePath $py -ArgumentList (@("-X", "utf8") + $pyArgs) -RedirectStandardOutput (Join-Path $ds "run_$name.log") `
        -RedirectStandardError (Join-Path $ds "run_$name.err") -PassThru -NoNewWindow -Wait
    if ($p.ExitCode -ne 0) { throw "$name failed with $($p.ExitCode) (see run_$name.err)" }
}

$env:PYTHONUTF8 = "1"
$env:OMP_NUM_THREADS = "4"
Push-Location $Sbv2
try {
    $models = Join-Path $ds "models"
    New-Item -ItemType Directory -Force $models | Out-Null
    if (-not (Get-ChildItem $models -Filter "G_*.pth" -ErrorAction SilentlyContinue)) {
        foreach ($f in "G_0.safetensors", "D_0.safetensors", "WD_0.safetensors") {
            Copy-Item (Join-Path $Sbv2 "pretrained_jp_extra\$f") (Join-Path $models $f) -Force
        }
    }
    if ($Steps -contains "bert") {
        Assert-GpuFree
        Invoke-Py "bert" @("bert_gen.py", "-c", $cfg)
    }
    if ($Steps -contains "style") {
        Assert-GpuFree
        Invoke-Py "style" @("style_gen.py", "-c", $cfg, "--num_processes", "4")
        Invoke-Py "styles" @((Join-Path $here "lo_train_data.py"), "styles", "--out", $Out, "--pilot", $Pilot)
    }
    if ($Steps -contains "train") {
        Assert-GpuFree
        $c = Get-Content $cfg -Raw -Encoding utf8 | ConvertFrom-Json
        $nTrain = (Get-Content $c.data.training_files -Encoding utf8 | Measure-Object -Line).Lines
        $spe = [math]::Ceiling($nTrain / $c.train.batch_size)
        $assets = Join-Path $Sbv2 "model_assets\$model"
        $log = Join-Path $ds "run_train.log"
        $p = Start-Process -FilePath $py -ArgumentList @("-X", "utf8", "train_ms_jp_extra.py", "-c", $cfg, "-m", $ds, "--no_progress_bar", "--skip_default_style") `
            -RedirectStandardOutput $log -RedirectStandardError (Join-Path $ds "run_train.err") -PassThru -NoNewWindow
        $st = Start-Process -FilePath $py -ArgumentList @("-X", "utf8", (Join-Path $here "lo_train_status.py"), "--models", $models,
            "--assets", $assets, "--steps-per-epoch", $spe, "--epochs", $c.train.epochs, "--out", $Status, "--pid", $p.Id, "--every", 60) `
            -PassThru -WindowStyle Hidden
        $null = $p.Handle      # keep the handle: without it ExitCode is empty after the process ends (PowerShell 5.1)
        $p.WaitForExit()
        $code = $p.ExitCode
        $st.WaitForExit(180000) | Out-Null
        if ($code -ne 0) { throw "training exited with $code (see run_train.err)" }
        # the inference set: config + style vectors next to the checkpoints
        Copy-Item $cfg (Join-Path $assets "config.json") -Force
        if (Test-Path (Join-Path $ds "style_vectors.npy")) { Copy-Item (Join-Path $ds "style_vectors.npy") (Join-Path $assets "style_vectors.npy") -Force }
    }
}
finally {
    Pop-Location
    Copy-Item $bak $yml -Force
}
