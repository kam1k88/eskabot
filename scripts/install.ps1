# ============================================================
# LocalSTT — установка (Windows 11, PowerShell)
# Использование:
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Параметры:
#   -GigaAM    дополнительно поставить движок GigaAM (PyTorch, ~2+ ГБ)
#   -CudaTorch ставить CUDA-сборку torch (для GPU; без флага — CPU-сборка)
# ============================================================
param(
    [switch]$GigaAM,
    [switch]$CudaTorch
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Join-Path $PSScriptRoot "..")
$ProjectRoot = (Get-Location).Path

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Write-Ok($text)   { Write-Host "    [OK] $text" -ForegroundColor Green }
function Write-Warn2($text){ Write-Host "    [!]  $text" -ForegroundColor Yellow }

# ---------- 1. Python 3.11+ ----------
Write-Step "Поиск Python 3.11 или новее"

function Resolve-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += ,@("py", "-3.11")
        $candidates += ,@("py", "-3")
    }
    foreach ($name in @("python3.11", "python3", "python")) {
        if (Get-Command $name -ErrorAction SilentlyContinue) {
            $candidates += ,@($name, "")
        }
    }
    foreach ($c in $candidates) {
        $exe = $c[0]; $arg = $c[1]
        try {
            $version = if ($arg) { & $exe $arg --version 2>&1 } else { & $exe --version 2>&1 }
        } catch { continue }
        if ($version -match "Python 3\.(\d+)") {
            if ([int]$Matches[1] -ge 11) { return ,@($exe, $arg, $version) }
        }
    }
    return $null
}

$py = Resolve-Python
if (-not $py) {
    Write-Host "    [X]  Python 3.11+ не найден." -ForegroundColor Red
    Write-Host "         Установите с https://www.python.org/downloads/ (отметьте 'Add to PATH')" -ForegroundColor Red
    Write-Host "         или через winget: winget install Python.Python.3.11" -ForegroundColor Red
    exit 1
}
$pyExe = $py[0]; $pyArg = $py[1]
Write-Ok "Найден $($py[2]) ($pyExe $pyArg)"

# ---------- 2. Виртуальное окружение ----------
Write-Step "Виртуальное окружение .venv"
if (Test-Path ".venv\Scripts\python.exe") {
    Write-Ok "Уже существует"
} else {
    if ($pyArg) { & $pyExe $pyArg -m venv .venv } else { & $pyExe -m venv .venv }
    if ($LASTEXITCODE -ne 0) { Write-Host "    [X]  Не удалось создать .venv" -ForegroundColor Red; exit 1 }
    Write-Ok "Создано"
}
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

# ---------- 3. Зависимости ----------
Write-Step "Установка зависимостей (requirements.txt)"
& $VenvPython -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { Write-Host "    [X]  Ошибка обновления pip" -ForegroundColor Red; exit 1 }
& $VenvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "    [X]  Ошибка установки зависимостей" -ForegroundColor Red; exit 1 }
Write-Ok "Установлены"

if ($GigaAM) {
    Write-Step "Установка движка GigaAM"
    if ($CudaTorch) {
        Write-Host "    Ставлю CUDA-сборку PyTorch (большой загрузка, ~2.5 ГБ)..."
        & $VenvPython -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu126
        if ($LASTEXITCODE -ne 0) { Write-Host "    [X]  Ошибка установки torch (CUDA)" -ForegroundColor Red; exit 1 }
        & $VenvPython -m pip install "gigaam @ git+https://github.com/salute-developers/GigaAM.git"
    } else {
        & $VenvPython -m pip install "torch>=2.6" "torchaudio>=2.6"  # CPU-сборка с PyPI
        & $VenvPython -m pip install "gigaam @ git+https://github.com/salute-developers/GigaAM.git"
    }
    if ($LASTEXITCODE -ne 0) { Write-Host "    [X]  Ошибка установки GigaAM" -ForegroundColor Red; exit 1 }
    Write-Ok "GigaAM установлен"
}

# ---------- 4. FFmpeg ----------
Write-Step "Проверка FFmpeg"
$ffmpeg = Get-Command ffmpeg -ErrorAction SilentlyContinue
if ($ffmpeg) {
    $version = (& ffmpeg -version 2>$null | Select-Object -First 1)
    Write-Ok "$version"
} else {
    Write-Warn2 "FFmpeg не найден в PATH — он обязателен для конвертации аудио."
    Write-Warn2 "Установите:  winget install Gyan.FFmpeg"
    Write-Warn2 "или скачайте с https://www.gyan.dev/ffmpeg/builds/ и добавьте в PATH,"
    Write-Warn2 "либо укажите путь в .env (FFMPEG_PATH / FFPROBE_PATH)."
}

# ---------- 5. Рабочие директории и .env ----------
Write-Step "Рабочие директории"
foreach ($dir in @("temp", "logs", "models")) {
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
}
Write-Ok "temp/, logs/, models/"

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Warn2 "Создан .env из шаблона — ОБЯЗАТЕЛЬНО заполните BOT_TOKEN и ALLOWED_USER_IDS"
} else {
    Write-Ok ".env уже существует"
}

Write-Host "`nУстановка завершена." -ForegroundColor Green
Write-Host "Дальше: заполните .env, затем scripts\check_environment.ps1 и scripts\start.ps1"
if (-not $GigaAM) {
    Write-Host "Для движка GigaAM (рекомендуется для русского): scripts\install.ps1 -GigaAM"
}
exit 0
