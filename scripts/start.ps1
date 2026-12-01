# ============================================================
# LocalSTT — запуск бота
# Использование: powershell -ExecutionPolicy Bypass -File scripts\start.ps1
# Код выхода процесса python пробрасывается наружу (для Task Scheduler).
# ============================================================
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Join-Path $PSScriptRoot "..")

$VenvPython = ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[X] Виртуальное окружение не найдено. Сначала запустите scripts\install.ps1" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path ".env")) {
    Write-Host "[X] Нет файла .env. Скопируйте .env.example в .env и заполните (BOT_TOKEN, ALLOWED_USER_IDS)." -ForegroundColor Red
    exit 1
}

Write-Host "Запуск LocalSTT-бота... (Ctrl+C — остановка)" -ForegroundColor Cyan
& $VenvPython bot.py
$code = $LASTEXITCODE

if ($code -ne 0) {
    Write-Host "`nБот завершился с кодом $code." -ForegroundColor Yellow
    Write-Host "2 = ошибка конфигурации (.env), 3 = не загрузилась модель."
    Write-Host "Подробности: logs\bot.log"
} else {
    Write-Host "`nБот остановлен штатно." -ForegroundColor Green
}
exit $code
