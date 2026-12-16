$ErrorActionPreference = "Stop"

foreach ($container in @(
    "data-layer-exercise-postgres",
    "data-layer-exercise-redis"
)) {
    & podman container exists $container
    if ($LASTEXITCODE -eq 0) {
        & podman stop $container
        if ($LASTEXITCODE -ne 0) {
            throw "Could not stop $container."
        }
    }
}

Write-Output "Exercise containers stopped. Volumes and database data were preserved."
