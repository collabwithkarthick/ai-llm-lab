$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$envFile = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $PSScriptRoot ".env.example") $envFile
    Write-Output "Created .env from .env.example. Review it before sharing this machine."
}

Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([^#=\s]+)\s*=\s*(.*?)\s*$') {
        Set-Item -Path "Env:$($matches[1])" -Value $matches[2]
    }
}

if (-not $env:POSTGRES_DB) { $env:POSTGRES_DB = "data_layer" }
if (-not $env:POSTGRES_USER) { $env:POSTGRES_USER = "exercise" }
if (-not $env:POSTGRES_PASSWORD) {
    throw "POSTGRES_PASSWORD is missing from .env."
}

& podman info --format "{{.Host.OS}}"
if ($LASTEXITCODE -ne 0) {
    throw "Podman is unavailable. Start the Podman machine with 'podman machine start'."
}

& podman network exists data-layer-exercise
if ($LASTEXITCODE -ne 0) {
    & podman network create data-layer-exercise
    if ($LASTEXITCODE -ne 0) { throw "Could not create Podman network." }
}

foreach ($volume in @("data_layer_postgres_data", "data_layer_redis_data")) {
    & podman volume exists $volume
    if ($LASTEXITCODE -ne 0) {
        & podman volume create $volume
        if ($LASTEXITCODE -ne 0) { throw "Could not create volume $volume." }
    }
}

$postgresName = "data-layer-exercise-postgres"
& podman container exists $postgresName
if ($LASTEXITCODE -eq 0) {
    $running = & podman inspect --format "{{.State.Running}}" $postgresName
    if ($running -ne "true") {
        & podman start $postgresName
        if ($LASTEXITCODE -ne 0) { throw "Could not start $postgresName." }
    }
} else {
    $sqlDirectory = (Resolve-Path (Join-Path $PSScriptRoot "sql")).Path
    & podman run -d `
        --name $postgresName `
        --network data-layer-exercise `
        --network-alias postgres `
        --publish 127.0.0.1:5432:5432 `
        --env "POSTGRES_DB=$env:POSTGRES_DB" `
        --env "POSTGRES_USER=$env:POSTGRES_USER" `
        --env "POSTGRES_PASSWORD=$env:POSTGRES_PASSWORD" `
        --mount "type=volume,source=data_layer_postgres_data,target=/var/lib/postgresql/data" `
        --mount "type=bind,source=$sqlDirectory,target=/docker-entrypoint-initdb.d,ro" `
        --health-cmd "pg_isready -U $env:POSTGRES_USER -d $env:POSTGRES_DB" `
        --health-interval 5s `
        --health-timeout 3s `
        --health-retries 10 `
        postgres:17-alpine
    if ($LASTEXITCODE -ne 0) { throw "Could not create the PostgreSQL container." }
}

$redisName = "data-layer-exercise-redis"
& podman container exists $redisName
if ($LASTEXITCODE -eq 0) {
    $running = & podman inspect --format "{{.State.Running}}" $redisName
    if ($running -ne "true") {
        & podman start $redisName
        if ($LASTEXITCODE -ne 0) { throw "Could not start $redisName." }
    }
} else {
    & podman run -d `
        --name $redisName `
        --network data-layer-exercise `
        --network-alias redis `
        --publish 127.0.0.1:6379:6379 `
        --mount "type=volume,source=data_layer_redis_data,target=/data" `
        --health-cmd "redis-cli ping" `
        --health-interval 5s `
        --health-timeout 3s `
        --health-retries 10 `
        redis:7.4-alpine redis-server --appendonly yes
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Redis container." }
}

foreach ($container in @($postgresName, $redisName)) {
    $healthy = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        $status = & podman inspect --format "{{.State.Health.Status}}" $container 2>$null
        if ($status -eq "healthy") {
            $healthy = $true
            break
        }
        Start-Sleep -Seconds 2
    }
    if (-not $healthy) {
        & podman logs --tail 30 $container
        throw "Container $container did not become healthy."
    }
}

Write-Output "PostgreSQL and Redis are healthy."
Write-Output "PostgreSQL: 127.0.0.1:5432"
Write-Output "Redis: 127.0.0.1:6379"
