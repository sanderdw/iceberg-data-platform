# Install a released Iceberg Data Platform with Docker Desktop.
& {
    $ErrorActionPreference = 'Stop'
    $InstallDir = if ($env:ICEBERG_INSTALL_DIR) { $env:ICEBERG_INSTALL_DIR } else { Join-Path $HOME 'iceberg-data-platform' }
    $ReleaseUrl = 'https://github.com/sanderdw/iceberg-data-platform/releases'
    $ReleaseTag = 'latest'
    $SetupImage = 'ghcr.io/sanderdw/iceberg-data-platform-portal:latest'
    $TemporaryDir = Join-Path ([IO.Path]::GetTempPath()) ('iceberg-install-' + [guid]::NewGuid().ToString('N'))
    # Conversational BI's setup writes llm.env from these variables (names only: no value reaches a
    # command line) or, in a terminal, from its questions.
    $CbiVariables = @('LLM_MODEL', 'BI_ALLOW_TEST_MODEL', 'GOOGLE_API_KEY', 'ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'AWS_BEARER_TOKEN_BEDROCK', 'AWS_REGION', 'OPENROUTER_API_KEY')
    # Machine Learning's setup takes the same variables, and in a terminal offers Conversational BI's LLM.
    $MlVariables = @('LLM_MODEL', 'ML_ALLOW_TEST_MODEL', 'GOOGLE_API_KEY', 'ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'AWS_BEARER_TOKEN_BEDROCK', 'AWS_REGION', 'OPENROUTER_API_KEY')
    $Interactive = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected -and
        -not ([Environment]::GetCommandLineArgs() | Where-Object { $_ -match '^-NonI' })

    function Invoke-Docker {
        & docker @args
        if ($LASTEXITCODE -ne 0) { throw "Docker failed (exit $LASTEXITCODE). Check the output above." }
    }
    function Invoke-AdminCompose {
        Invoke-Docker compose --env-file "$InstallDir/.env" -f "$InstallDir/compose.yaml" @args
    }
    function Invoke-UsersCompose {
        Invoke-Docker compose --env-file "$InstallDir/.env" -f "$InstallDir/compose.users.yaml" @args
    }
    function Invoke-CbiCompose {
        Invoke-Docker compose --env-file "$InstallDir/conversationalbi/.env" -f "$InstallDir/conversationalbi/compose.yaml" @args
    }
    function Invoke-DbtCompose {
        Invoke-Docker compose --env-file "$InstallDir/dbt/.env" -f "$InstallDir/dbt/compose.yaml" @args
    }
    function Invoke-IngestionCompose {
        Invoke-Docker compose --env-file "$InstallDir/ingestion/.env" -f "$InstallDir/ingestion/compose.yaml" @args
    }
    function Invoke-ReplicationCompose {
        Invoke-Docker compose --env-file "$InstallDir/replication/.env" -f "$InstallDir/replication/compose.yaml" @args
    }
    function Invoke-MaintenanceCompose {
        Invoke-Docker compose --env-file "$InstallDir/maintenance/.env" -f "$InstallDir/maintenance/compose.yaml" @args
    }
    function Invoke-EvaluationsCompose {
        Invoke-Docker compose --env-file "$InstallDir/evaluations/.env" -f "$InstallDir/evaluations/compose.yaml" @args
    }
    function Invoke-MlCompose {
        Invoke-Docker compose --env-file "$InstallDir/ml/.env" -f "$InstallDir/ml/compose.yaml" @args
    }
    function Invoke-NotebooksCompose {
        Invoke-Docker compose --env-file "$InstallDir/notebooks/.env" -f "$InstallDir/notebooks/compose.yaml" @args
    }
    function Get-FileValue($Path, $Key) {
        (Get-Content $Path | Where-Object { $_.StartsWith("$Key=") } | Select-Object -Last 1) -replace '^[^=]*=', ''
    }

    Get-Command docker -ErrorAction Stop | Out-Null
    Get-Command tar -ErrorAction Stop | Out-Null
    Invoke-Docker compose version | Out-Null
    $ContainerOS = Invoke-Docker info --format '{{.OSType}}'
    if ($ContainerOS -ne 'linux') { throw 'Start Docker Desktop and switch to Linux containers first.' }
    if ((Test-Path "$InstallDir/.git") -or (Test-Path "$InstallDir/Dockerfile")) {
        throw 'The target is a source checkout. Set ICEBERG_INSTALL_DIR to a separate directory.'
    }
    # Conversational BI is optional: asked for, already installed, or accepted at the prompt.
    # An LLM in the environment means Conversational BI, unless ICEBERG_EXTENSIONS names the extensions itself.
    $Cbi = (@($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'conversationalbi') -or
        ([bool]$env:LLM_MODEL -and $null -eq $env:ICEBERG_EXTENSIONS)
    $CbiRegistered = (Test-Path "$InstallDir/conversationalbi/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?conversationalbi=' -Quiet)
    if ($CbiRegistered) { $Cbi = $true }
    if (-not $Cbi -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Conversational BI, a chat that answers from your semantic models with an LLM`n(OpenAI, Anthropic, Google Gemini or Amazon Bedrock)? [y/N]"
        $Cbi = $Answer -match '^[Yy]'
    }
    # The dbt extension likewise.
    $Dbt = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'dbt'
    $DbtRegistered = (Test-Path "$InstallDir/dbt/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?dbt=' -Quiet)
    if ($DbtRegistered) { $Dbt = $true }
    if (-not $Dbt -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add dbt pipelines, where AI agents build and test dbt models on your tables? Its launcher`nuses the Docker socket to start each run in an isolated container. [y/N]"
        $Dbt = $Answer -match '^[Yy]'
    }
    # And the Ingestion (dlt) extension.
    $Ingestion = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'ingestion'
    $IngestionRegistered = (Test-Path "$InstallDir/ingestion/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?ingestion=' -Quiet)
    if ($IngestionRegistered) { $Ingestion = $true }
    if (-not $Ingestion -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Ingestion (dlt), which loads REST APIs, databases and files into your tables? Its launcher`nuses the Docker socket to start each run in an isolated container. [y/N]"
        $Ingestion = $Answer -match '^[Yy]'
    }
    # And the Replication (OLake) extension (beta).
    $Replication = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'replication'
    $ReplicationRegistered = (Test-Path "$InstallDir/replication/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?replication=' -Quiet)
    if ($ReplicationRegistered) { $Replication = $true }
    if (-not $Replication -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Replication (OLake, beta), which keeps operational databases in step with your tables? Its launcher`nuses the Docker socket to start each run in an isolated container. [y/N]"
        $Replication = $Answer -match '^[Yy]'
    }
    # And the Maintenance extension (beta).
    $Maintenance = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'maintenance'
    $MaintenanceRegistered = (Test-Path "$InstallDir/maintenance/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?maintenance=' -Quiet)
    if ($MaintenanceRegistered) { $Maintenance = $true }
    if (-not $Maintenance -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Maintenance (beta), which expires old snapshots, compacts small files and removes orphan files`nin your tables? Its launcher uses the Docker socket to start each run in an isolated container. [y/N]"
        $Maintenance = $Answer -match '^[Yy]'
    }
    # And the Evaluations extension, which checks Conversational BI's answers: only with it.
    $Evaluations = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'evaluations'
    $EvaluationsRegistered = (Test-Path "$InstallDir/evaluations/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?evaluations=' -Quiet)
    if ($EvaluationsRegistered) { $Evaluations = $true }
    if (-not $Evaluations -and $Cbi -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Evaluations, which checks Conversational BI's answers against questions with known answers? [y/N]"
        $Evaluations = $Answer -match '^[Yy]'
    }
    if ($Evaluations -and -not $Cbi) {
        throw 'Evaluations checks Conversational BI: add conversationalbi to ICEBERG_EXTENSIONS as well.'
    }
    # And Machine Learning, which trains and explains models with an agent; it needs an LLM like Conversational BI.
    $Ml = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'ml'
    $MlRegistered = (Test-Path "$InstallDir/ml/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?ml=' -Quiet)
    if ($MlRegistered) { $Ml = $true }
    if (-not $Ml -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Machine Learning, where an agent interviews you, trains and explains a model on your tables`nand writes its predictions? It uses an LLM, and its launcher uses the Docker socket. [y/N]"
        $Ml = $Answer -match '^[Yy]'
    }
    # And Notebooks (marimo), isolated per-user Python notebooks signing in as the user via Bridge user-tokens.
    $Notebooks = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'notebooks'
    $NotebooksRegistered = (Test-Path "$InstallDir/notebooks/.env.bridge") -and (Test-Path "$InstallDir/.env") -and
        [bool](Select-String -Path "$InstallDir/.env" -Pattern '^PLATFORM_EXTENSIONS=(.*,)?notebooks=' -Quiet)
    if ($NotebooksRegistered) { $Notebooks = $true }
    if (-not $Notebooks -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add Notebooks (marimo), for isolated Python notebooks with PyIceberg, DuckDB, Polars and dlt?`nIts launcher uses the Docker socket to start each session in an isolated container. [y/N]"
        $Notebooks = $Answer -match '^[Yy]'
    }
    # pgAdmin only shows the Polaris metadata database, to learn from.
    $PgAdmin = @($env:ICEBERG_EXTENSIONS -split ',' | ForEach-Object { $_.Trim() }) -contains 'pgadmin'
    if ((Test-Path "$InstallDir/.env") -and (Select-String -Path "$InstallDir/.env" -Pattern '^COMPOSE_PROFILES=(.*,)?pgadmin(,|$)' -Quiet)) { $PgAdmin = $true }
    if (-not $PgAdmin -and -not $env:ICEBERG_EXTENSIONS -and $Interactive) {
        $Answer = Read-Host "Add pgAdmin, to look inside the Polaris metadata database and learn how the catalog`nstores tables? Not needed to use the platform. [y/N]"
        $PgAdmin = $Answer -match '^[Yy]'
    }

    try {
        New-Item -ItemType Directory -Path $TemporaryDir | Out-Null
        Write-Host "Downloading release $ReleaseTag..."
        $DownloadUrl = if ($ReleaseTag -eq 'latest') { "$ReleaseUrl/latest/download" } else { "$ReleaseUrl/download/$ReleaseTag" }
        # TLS 1.2 also supports Windows PowerShell 5.1 on older system defaults.
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing "$DownloadUrl/SHA256SUMS" -OutFile "$TemporaryDir/SHA256SUMS"
        $Entries = @(Get-Content "$TemporaryDir/SHA256SUMS" | ForEach-Object {
            if ($_ -match '^([0-9a-f]{64})  (iceberg-data-platform-([0-9]+\.[0-9]+\.[0-9]+)-install\.tar\.gz)$') {
                [PSCustomObject]@{ Hash = $Matches[1]; Archive = $Matches[2]; Version = $Matches[3] }
            }
        })
        if ($Entries.Count -ne 1) { throw 'The selected release must contain exactly one installation bundle.' }
        $Entry = $Entries[0]
        $ArchivePath = Join-Path $TemporaryDir $Entry.Archive
        if ($ReleaseTag -eq 'latest') { $DownloadUrl = "$ReleaseUrl/download/v$($Entry.Version)" }
        Invoke-WebRequest -UseBasicParsing "$DownloadUrl/$($Entry.Archive)" -OutFile $ArchivePath
        $Hasher = [Security.Cryptography.SHA256]::Create()
        try {
            $ActualHash = [BitConverter]::ToString($Hasher.ComputeHash([IO.File]::ReadAllBytes($ArchivePath))).Replace('-', '')
        }
        finally { $Hasher.Dispose() }
        if ($ActualHash -ne $Entry.Hash) { throw 'Installation bundle checksum failed.' }
        $BundleDir = Join-Path $TemporaryDir 'bundle'
        New-Item -ItemType Directory -Path $BundleDir | Out-Null
        & tar -xzf $ArchivePath -C $BundleDir --strip-components=1
        if ($LASTEXITCODE -ne 0) { throw 'Could not extract the installation bundle.' }
        foreach ($File in @('compose.yaml', 'compose.users.yaml', '.env.example', 'scripts/setup.py', 'pgadmin/servers.json',
                'conversationalbi/compose.yaml', 'conversationalbi/scripts/setup.py', 'dbt/compose.yaml', 'dbt/scripts/setup.py',
                'dbt/iceberg_dbt.py', 'ingestion/compose.yaml', 'ingestion/scripts/setup.py',
                'replication/compose.yaml', 'replication/scripts/setup.py',
                'maintenance/compose.yaml', 'maintenance/scripts/setup.py',
                'evaluations/compose.yaml', 'evaluations/scripts/setup.py', 'ml/compose.yaml', 'ml/scripts/setup.py',
                'notebooks/compose.yaml', 'notebooks/scripts/setup.py')) {
            if (!(Test-Path "$BundleDir/$File" -PathType Leaf)) { throw "Installation bundle is missing $File" }
        }

        New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
        $InstallDir = (Resolve-Path $InstallDir).Path
        foreach ($File in @('compose.yaml', 'compose.users.yaml', 'compose.lan.yaml', 'compose.users.lan.yaml', 'conversationalbi/compose.yaml',
                'dbt/compose.yaml', 'ingestion/compose.yaml', 'replication/compose.yaml', 'maintenance/compose.yaml',
                'evaluations/compose.yaml', 'ml/compose.yaml', 'notebooks/compose.yaml')) {
            if (Test-Path "$InstallDir/$File") { Copy-Item "$InstallDir/$File" "$InstallDir/$File.bak" -Force }
        }
        Get-ChildItem -Force $BundleDir | Copy-Item -Destination $InstallDir -Recurse -Force
        # Only a new .env still holds the password the administrator signs in with.
        $NewEnv = !(Test-Path "$InstallDir/.env")
        Write-Host "Preparing credentials in $InstallDir/.env..."
        Invoke-Docker pull $SetupImage
        $SetupArgs = @(if ($PgAdmin) { '--pgadmin' })
        Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" `
            --entrypoint python $SetupImage /install/scripts/setup.py @SetupArgs
        if ($Cbi) {
            if (-not $CbiRegistered) {
                # Before the platform starts, so it creates the extension's sign-in clients right away.
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension conversationalbi --origin http://localhost:3007 `
                    --handshake /install/conversationalbi/.env.bridge | Out-Null
            }
            Write-Host "Preparing Conversational BI in $InstallDir/conversationalbi..."
            $CbiArgs = @('run', '--rm', '--mount', "type=bind,src=$InstallDir,dst=/install", '--entrypoint', 'python')
            foreach ($Name in $CbiVariables) { $CbiArgs += @('-e', $Name) }
            if ($Interactive) { $CbiArgs += @('-i', '-t') }
            Invoke-Docker @CbiArgs $SetupImage /install/conversationalbi/scripts/setup.py
        }
        if ($Dbt) {
            if (-not $DbtRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension dbt --origin http://localhost:3004 `
                    --handshake /install/dbt/.env.bridge | Out-Null
            }
            Write-Host "Preparing dbt pipelines in $InstallDir/dbt..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/dbt/scripts/setup.py | Out-Null
            # dbt commands from a terminal, next to iceberg_connect.py.
            Copy-Item "$InstallDir/dbt/iceberg_dbt.py" "$InstallDir/iceberg_dbt.py" -Force
        }
        if ($Ingestion) {
            if (-not $IngestionRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension ingestion --origin http://localhost:3008 `
                    --handshake /install/ingestion/.env.bridge | Out-Null
            }
            Write-Host "Preparing Ingestion (dlt) in $InstallDir/ingestion..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/ingestion/scripts/setup.py | Out-Null
        }
        if ($Replication) {
            if (-not $ReplicationRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension replication --origin http://localhost:3014 `
                    --handshake /install/replication/.env.bridge | Out-Null
            }
            Write-Host "Preparing Replication (OLake) in $InstallDir/replication..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/replication/scripts/setup.py | Out-Null
        }
        if ($Maintenance) {
            if (-not $MaintenanceRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension maintenance --origin http://localhost:3013 `
                    --handshake /install/maintenance/.env.bridge | Out-Null
            }
            Write-Host "Preparing Maintenance in $InstallDir/maintenance..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/maintenance/scripts/setup.py | Out-Null
        }
        if ($Evaluations) {
            if (-not $EvaluationsRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension evaluations --origin http://localhost:3012 `
                    --handshake /install/evaluations/.env.bridge | Out-Null
            }
            Write-Host "Preparing Evaluations in $InstallDir/evaluations..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/evaluations/scripts/setup.py | Out-Null
        }
        if ($Ml) {
            if (-not $MlRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension ml --origin http://localhost:3015 `
                    --handshake /install/ml/.env.bridge | Out-Null
            }
            Write-Host "Preparing Machine Learning in $InstallDir/ml..."
            $MlArgs = @('run', '--rm', '--mount', "type=bind,src=$InstallDir,dst=/install", '--entrypoint', 'python')
            foreach ($Name in $MlVariables) { $MlArgs += @('-e', $Name) }
            if ($Interactive) { $MlArgs += @('-i', '-t') }
            Invoke-Docker @MlArgs $SetupImage /install/ml/scripts/setup.py
        }
        if ($Notebooks) {
            if (-not $NotebooksRegistered) {
                Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                    /install/scripts/setup.py --extension notebooks --origin http://localhost:3016 `
                    --handshake /install/notebooks/.env.bridge | Out-Null
            }
            Write-Host "Preparing Notebooks (marimo) in $InstallDir/notebooks..."
            Invoke-Docker run --rm --mount "type=bind,src=$InstallDir,dst=/install" --entrypoint python $SetupImage `
                /install/notebooks/scripts/setup.py | Out-Null
        }

        Write-Host 'Pulling images...'
        Invoke-AdminCompose pull
        Invoke-UsersCompose pull
        if ($Cbi) { Invoke-CbiCompose pull }
        # The images profile adds the runner image, which the launcher starts for every run.
        if ($Dbt) { Invoke-DbtCompose --profile images pull }
        if ($Ingestion) { Invoke-IngestionCompose --profile images pull }
        if ($Replication) { Invoke-ReplicationCompose --profile images pull }
        if ($Maintenance) { Invoke-MaintenanceCompose --profile images pull }
        if ($Evaluations) { Invoke-EvaluationsCompose pull }
        if ($Ml) { Invoke-MlCompose --profile images pull }
        if ($Notebooks) { Invoke-NotebooksCompose --profile images pull }
        Write-Host 'Starting administration and data services...'
        Invoke-AdminCompose up -d --no-build --wait --wait-timeout 300
        Write-Host 'Starting the user portal...'
        Invoke-UsersCompose up -d --no-build --wait --wait-timeout 300 users
        if ($Cbi) {
            Write-Host 'Starting Conversational BI...'
            Invoke-CbiCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Dbt) {
            Write-Host 'Starting dbt pipelines...'
            Invoke-DbtCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Ingestion) {
            Write-Host 'Starting Ingestion (dlt)...'
            Invoke-IngestionCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Replication) {
            Write-Host 'Starting Replication (OLake)...'
            Invoke-ReplicationCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Maintenance) {
            Write-Host 'Starting Maintenance...'
            Invoke-MaintenanceCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Evaluations) {
            Write-Host 'Starting Evaluations...'
            Invoke-EvaluationsCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Ml) {
            Write-Host 'Starting Machine Learning...'
            Invoke-MlCompose up -d --no-build --wait --wait-timeout 300
        }
        if ($Notebooks) {
            Write-Host 'Starting Notebooks (marimo)...'
            Invoke-NotebooksCompose up -d --no-build --wait --wait-timeout 300
        }
        $ShownDir = $InstallDir
        foreach ($Separator in @('/', '\')) {
            if ($HOME -and $InstallDir.StartsWith("$HOME$Separator")) { $ShownDir = '~' + $InstallDir.Substring($HOME.Length) }
        }
        # Quote the full path when it needs quoting.
        $LocationDir = if ($ShownDir -match '^[\w~./\\:-]+$') { $ShownDir } else { "`"$InstallDir`"" }
        function Get-EnvValue($Key) { Get-FileValue "$InstallDir/.env" $Key }
        $Password = "the one you chose at first sign-in (initial: PLATFORM_ADMIN_PASSWORD in $ShownDir/.env)"
        if ($NewEnv) { $Password = "$(Get-EnvValue PLATFORM_ADMIN_PASSWORD)  (temporary: you choose a new one at first sign-in)" }
        # A kept .env can hold other ports or a quick-share session's public addresses.
        $PortalOrigin = (Get-EnvValue PORTAL_ORIGIN).TrimEnd('/')
        $UserOrigin = (Get-EnvValue USER_ORIGIN).TrimEnd('/')
        Write-Host "`nIceberg Data Platform $($Entry.Version) is running."
        Write-Host "`n1. Sign in to the administration portal"
        Write-Host "   $PortalOrigin/#guide"
        Write-Host "   Username  $(Get-EnvValue PLATFORM_ADMIN_USERNAME)"
        Write-Host "   Password  $Password"
        Write-Host "`n2. Create a team and a user, then sign in as that user in the user portal"
        Write-Host "   $UserOrigin/#guide"
        Write-Host '   Or skip the setup: the demo-company skill below creates teams, users and databases for you'
        $Stop = ''
        $Start = ''
        $Step = 3
        if ($Cbi) {
            $Model = Get-FileValue "$InstallDir/conversationalbi/llm.env" LLM_MODEL
            if (-not $Model) { $Model = 'not set: add LLM_MODEL and its key to conversationalbi/llm.env' }
            Write-Host "`n$Step. Ask questions in Conversational BI"
            Write-Host "   $(Get-FileValue "$InstallDir/conversationalbi/.env.bridge" EXTENSION_ORIGIN)"
            Write-Host '   A team administrator enables it once per environment: Enable, in the chat'
            Write-Host "   Model    $Model"
            Write-Host "   Change   edit $ShownDir/conversationalbi/llm.env, then"
            Write-Host "            Set-Location $LocationDir; docker compose -f conversationalbi/compose.yaml up -d --wait"
            $Stop = 'docker compose -f conversationalbi/compose.yaml down; '
            $Start = '; docker compose -f conversationalbi/compose.yaml up -d --wait'
            $Step++
        }
        if ($Dbt) {
            $DbtOrigin = (Get-FileValue "$InstallDir/dbt/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Build pipelines with dbt"
            Write-Host "   $DbtOrigin"
            Write-Host '   A team administrator enables it once per environment: ask your agent (enable_environment)'
            Write-Host "   MCP      $DbtOrigin/mcp, client ID iceberg-dbt-mcp"
            Write-Host '   Skill    dbt-platform: ask your agent, for example "Build a pipeline for my sales data"'
            Write-Host "   Terminal Set-Location $LocationDir; uv run iceberg_dbt.py login (dbt commands that run on the platform)"
            $Stop = "docker compose -f dbt/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f dbt/compose.yaml up -d --wait"
            $Step++
        }
        if ($Ingestion) {
            $IngestionOrigin = (Get-FileValue "$InstallDir/ingestion/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Load data with Ingestion (dlt)"
            Write-Host "   $IngestionOrigin"
            Write-Host '   A team administrator enables it once per environment: Enable, on the page'
            Write-Host "   MCP      $IngestionOrigin/mcp, client ID iceberg-ingestion-mcp"
            Write-Host '   Skill    ingestion: ask your agent, for example "Load the orders table from our PostgreSQL"'
            $Stop = "docker compose -f ingestion/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f ingestion/compose.yaml up -d --wait"
            $Step++
        }
        if ($Replication) {
            $ReplicationOrigin = (Get-FileValue "$InstallDir/replication/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Keep databases in step with Replication (OLake, beta)"
            Write-Host "   $ReplicationOrigin"
            Write-Host '   A team administrator enables it once per environment: Enable, on the page'
            Write-Host "   MCP      $ReplicationOrigin/mcp, client ID iceberg-replication-mcp"
            Write-Host '   Skill    replication: ask your agent, for example "Replicate the orders tables of our PostgreSQL"'
            $Stop = "docker compose -f replication/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f replication/compose.yaml up -d --wait"
            $Step++
        }
        if ($Maintenance) {
            $MaintenanceOrigin = (Get-FileValue "$InstallDir/maintenance/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Keep tables healthy with Maintenance (beta)"
            Write-Host "   $MaintenanceOrigin"
            Write-Host '   A team administrator enables it once per environment: Enable, on the page'
            Write-Host "   MCP      $MaintenanceOrigin/mcp, client ID iceberg-maintenance-mcp"
            Write-Host '   Skill    maintenance: ask your agent, for example "Which of our tables need maintenance?"'
            $Stop = "docker compose -f maintenance/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f maintenance/compose.yaml up -d --wait"
            $Step++
        }
        if ($Evaluations) {
            $EvaluationsOrigin = (Get-FileValue "$InstallDir/evaluations/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Check the agent's answers with Evaluations"
            Write-Host "   $EvaluationsOrigin"
            Write-Host '   A team administrator enables it once per environment, next to Conversational BI'
            Write-Host "   MCP      $EvaluationsOrigin/mcp, client ID iceberg-evaluations-mcp"
            Write-Host '   Skill    agent-evaluations: ask your agent, for example "Check how well the agent answers our flight questions"'
            $Stop = "docker compose -f evaluations/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f evaluations/compose.yaml up -d --wait"
            $Step++
        }
        if ($Ml) {
            $MlOrigin = (Get-FileValue "$InstallDir/ml/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            $MlModel = Get-FileValue "$InstallDir/ml/llm.env" LLM_MODEL
            if (-not $MlModel) { $MlModel = 'not set: add LLM_MODEL and its key to ml/llm.env' }
            Write-Host "`n$Step. Train and explain models with Machine Learning"
            Write-Host "   $MlOrigin"
            Write-Host '   A team administrator enables it once per environment: Settings, in the header'
            Write-Host "   Model    $MlModel"
            Write-Host "   MCP      $MlOrigin/mcp, client ID iceberg-ml-mcp"
            Write-Host '   Skill    machine-learning: ask your agent, for example "Can we predict which customers will cancel?"'
            $Stop = "docker compose -f ml/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f ml/compose.yaml up -d --wait"
            $Step++
        }
        if ($Notebooks) {
            $NotebooksOrigin = (Get-FileValue "$InstallDir/notebooks/.env.bridge" EXTENSION_ORIGIN).TrimEnd('/')
            Write-Host "`n$Step. Explore data in marimo Notebooks"
            Write-Host "   $NotebooksOrigin"
            Write-Host '   A team administrator enables it once per environment: Settings, in the header'
            Write-Host "   MCP      $NotebooksOrigin/mcp, client ID iceberg-notebooks-mcp"
            Write-Host '   Skill    notebooks: ask your agent to launch a notebook or copy an example'
            $Stop = "docker compose -f notebooks/compose.yaml down; $Stop"
            $Start = "$Start; docker compose -f notebooks/compose.yaml up -d --wait"
        }
        Write-Host "`nInstalled in $ShownDir"
        Write-Host "   Stop     Set-Location $LocationDir; $($Stop)docker compose -f compose.users.yaml down; docker compose down"
        Write-Host "   Start    Set-Location $LocationDir; docker compose up -d --wait; docker compose -f compose.users.yaml up -d --wait users$Start"
        Write-Host '   Update   run the install command again; your data and .env are kept'
        Write-Host "`nOptional"
        Write-Host '   Connect Python, DuckDB or DBeaver (needs uv):'
        Write-Host "     Set-Location $LocationDir; uv run iceberg_connect.py login"
        if ($PgAdmin) {
            $PgAdminPort = Get-EnvValue PGADMIN_PORT
            if (-not $PgAdminPort) { $PgAdminPort = '5050' }
            Write-Host '   pgAdmin, to look inside the Polaris metadata database:'
            Write-Host "     http://localhost:$PgAdminPort  (PGADMIN_EMAIL and PGADMIN_PASSWORD in $ShownDir/.env)"
        }
        Write-Host '   Skills for coding agents such as Claude Code, Codex and GitHub Copilot:'
        Write-Host '     quick-share    Share the portals for a class or demo over temporary HTTPS links'
        Write-Host '     demo-company   Create an Energy, Webshop or Retail demo company, one account per participant'
        Write-Host '     semantic-model Build a semantic model by interview, tested against your own data'
        Write-Host "   Open your agent in $ShownDir and ask, for example: `"Set up a demo company for my class`""
    }
    finally {
        if (Test-Path $TemporaryDir) { Remove-Item $TemporaryDir -Recurse -Force }
    }
}
