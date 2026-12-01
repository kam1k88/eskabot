# ============================================================
# LocalSTT — проверка окружения: Python, venv, FFmpeg, GPU/CUDA, .env
# Использование: powershell -ExecutionPolicy Bypass -File scripts\check_environment.ps1
# ============================================================
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath (Join-Path $PSScriptRoot "..")

$script:Failures = 0
function Add-Result([bool]$ok, [string]$name, [string]$detail) {
    if ($ok) {
        Write-Host "  [OK]   ${name}: $detail" -ForegroundColor Green
    } else {
        Write-Host "  [FAIL] ${name}: $detail" -ForegroundColor Red
        $script:Failures++
    }
}

Write-Host "=== LocalSTT: проверка окружения ===" -ForegroundColor Cyan

# ---------- 1. Python ----------
$pythonVersion = try { (& python --version 2>&1 | Select-Object -First 1) } catch { "не найден" }
$pythonOk = ($pythonVersion -match "Python 3\.(\d+)") -and ([int]$Matches[1] -ge 11)
Add-Result $pythonOk "Python 3.11+" "$pythonVersion"

# ---------- 2. venv ----------
$VenvPython = ".venv\Scripts\python.exe"
$hasVenv = Test-Path $VenvPython
$venvDetail = if ($hasVenv) { (& $VenvPython --version 2>&1 | Select-Object -First 1) } else { "нет .venv — запустите scripts\install.ps1" }
Add-Result $hasVenv "Виртуальное окружение" "$venvDetail"

# ---------- 3. FFmpeg / ffprobe ----------
$ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
$ffprobe = Get-Command ffprobe -ErrorAction SilentlyContinue
$ffmpegVersion = if ($ffmpeg) { (& ffmpeg -version 2>$null | Select-Object -First 1) } else { "не найден в PATH" }
Add-Result (($null -ne $ffmpeg) -and ($null -ne $ffprobe)) "FFmpeg + ffprobe" "$ffmpegVersion"

# ---------- 4. GPU (NVIDIA) ----------
Write-Host ""
Write-Host "--- GPU ---" -ForegroundColor Cyan
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvidiaSmi) {
    $gpuInfo = (& nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader 2>$null | Select-Object -First 1)
    if (-not $gpuInfo) { $gpuInfo = "информация недоступна" }
    Write-Host "  GPU: $gpuInfo"
} else {
    Write-Host "  GPU: nvidia-smi не найден (нет карты NVIDIA или драйвера)" -ForegroundColor Yellow
}

# ---------- 5. Конфигурация и CUDA (через venv) ----------
if ($hasVenv) {
    Write-Host ""
    Write-Host "--- Движок распознавания ---" -ForegroundColor Cyan

    $configOutput = & $VenvPython (Join-Path $PSScriptRoot "check_config.py") 2>&1
    if ($LASTEXITCODE -eq 0 -and "$configOutput" -match "engine=") {
        Write-Host "  [OK]   Конфигурация .env: $configOutput" -ForegroundColor Green
    } else {
        Add-Result $false "Конфигурация .env" "ошибка валидации — проверьте BOT_TOKEN / ALLOWED_USER_IDS (подробнее: $configOutput)"
    }

    $cudaCount = (& $VenvPython -c 'import ctranslate2; print(ctranslate2.get_cuda_device_count())' 2>$null | Select-Object -First 1)
    if ("$cudaCount" -match "^\d+$" -and [int]$cudaCount -gt 0) {
        Write-Host "  [OK]   CUDA для CTranslate2/whisper: доступна (устройств: $cudaCount)" -ForegroundColor Green
    } else {
        Write-Host "  [i]    CUDA для CTranslate2/whisper: недоступна (CPU-режим). Для GPU нужны драйвер NVIDIA и cuDNN 9 — см. README." -ForegroundColor Yellow
    }

    $torchCuda = (& $VenvPython -c 'import torch; print(torch.cuda.is_available())' 2>$null | Select-Object -First 1)
    if ("$torchCuda" -eq "True") {
        $gpuName = (& $VenvPython -c 'import torch; print(torch.cuda.get_device_name(0))' 2>$null | Select-Object -First 1)
        Write-Host "  [OK]   CUDA для torch/GigaAM: доступна ($gpuName)" -ForegroundColor Green
    } else {
        Write-Host "  [i]    torch/GigaAM: не установлен или CUDA недоступна" -ForegroundColor Yellow
    }
} else {
    Write-Host ""
    Write-Host "Проверка движка пропущена (нет .venv)." -ForegroundColor Yellow
}

# ---------- Итог ----------
Write-Host ""
Write-Host "=== Итог ===" -ForegroundColor Cyan
if ($script:Failures -gt 0) {
    Write-Host "Проблем: $($script:Failures). Исправьте [FAIL]-пункты и повторите." -ForegroundColor Red
    exit 1
}
Write-Host "Базовое окружение готово. Для полной проверки запустите бота: scripts\start.ps1" -ForegroundColor Green
exit 0
