# build-package.ps1 -- rebuild the single-file and refresh the ready-to-copy package folder.
# ASCII only (PS 5.1 reads scripts as ANSI). Run: powershell -NoProfile -File build-package.ps1
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dist = Join-Path $here 'dist'
$pkg = Join-Path $here 'package'
$dicts = Join-Path $pkg 'dicts'

# 1. rebuild single file
python (Join-Path $here 'build-wgime-pure.py')
if (-not (Test-Path (Join-Path $dist 'wgime-py.py'))) { throw 'dist\wgime-py.py missing after build' }

# 2. refresh package (清空内容再重建; 目录本身可能被某进程 cwd 占用, 不删目录只清内容)
New-Item -ItemType Directory -Force $pkg | Out-Null
Get-ChildItem $pkg -Recurse -Force | Remove-Item -Recurse -Force -EA SilentlyContinue
New-Item -ItemType Directory -Force $dicts | Out-Null
Copy-Item (Join-Path $dist 'wgime-py.py') $pkg -Force
Copy-Item (Join-Path $here 'run-csharp-plugin.ps1') $pkg -Force   # [csharp] sidecar
Copy-Item (Join-Path $here 'package-readme.txt') (Join-Path $pkg 'README.txt') -Force   # 目录说明（源在 package-readme.txt，勿手改 package\README.txt）

# 3. refresh dicts (码表 + import 产物) from shared\ -> package\dicts\
$src = Join-Path (Split-Path $here -Parent) 'shared'
foreach ($n in @('py.txt', 'wb.txt', 'ec.txt', 'trad.txt', 'pywfreq.txt', 'en-freq.txt', 'import_py.txt', 'import_wb.txt', 'import_ec.txt')) {
    $p = Join-Path $src $n
    if (Test-Path $p) { Copy-Item $p $dicts -Force } else { Write-Warning "missing $n in $src" }
}
# 4. config/tools/plugins 平级 -> package 根 (与 dicts 平级, 不与码表混)
foreach ($n in @('config.txt', 'tools.txt')) {
    $p = Join-Path $src $n
    if (Test-Path $p) { Copy-Item $p $pkg -Force } else { Write-Warning "missing $n in $src" }
}
$pd = Join-Path $pkg 'plugins'
New-Item -ItemType Directory -Force $pd | Out-Null
# plugins\*.txt -> package\plugins: ship only step-DSL/doc txt into python dist.
# txt files with a full [csharp] plugin block (C# calc/chat/clock/wgtranslate) are
# replaced by the same-function .py plugins and must NOT be copied (no csc path in
# production). README.txt keeps its [csharp] example block but has no code header
# so it is never registered as a plugin - keep it as documentation.
Get-ChildItem (Join-Path $src 'plugins\*.txt') -ErrorAction SilentlyContinue | ForEach-Object {
    $t = $_.Name
    if ($t -ne 'README.txt') {
        $raw = Get-Content $_.FullName -Raw
        if ($raw -match '(?s)\[csharp\].*?\[/csharp\]') { return }   # pure C# plugin source -> skip
    }
    Copy-Item $_.FullName $pd -Force
}
# 纯 Python 插件 (.py) 也拷进 package\plugins: 生产环境外部插件目录 (load_py_plugins 扫 APP_DIR/plugins)
Copy-Item (Join-Path $here 'plugins\*.py') $pd -Force -ErrorAction SilentlyContinue
# 插件旁边若带了二进制附件(.dll 等)也一并拷进 package\plugins —— 插件按"自己旁边的文件"找附件
Copy-Item (Join-Path $here 'plugins\*.dll') $pd -Force -ErrorAction SilentlyContinue

$size = [math]::Round((Get-ChildItem -Recurse $pkg | Measure-Object -Property Length -Sum).Sum / 1MB, 1)
Write-Host ('package ready: ' + $pkg + ' (' + $size + ' MB)')
Write-Host ('  wgime-py.py: ' + (Get-Item (Join-Path $pkg 'wgime-py.py')).Length + ' bytes')
