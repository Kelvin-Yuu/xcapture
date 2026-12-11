# 打包 exe：准备 .venv -> 安装构建依赖 -> PyInstaller 单文件
# 用法:  .\build.ps1            打包
#        .\build.ps1 -Clean     只清理构建产物
# 说明:  本文件必须保存为「UTF-8 带 BOM」，否则 PowerShell 5 会按 ANSI 解析导致中文乱码。

param(
    [switch]$Clean
)

$ErrorActionPreference = 'Continue'
Set-Location -Path $PSScriptRoot

$PipArgs = @('-i', 'https://pypi.tuna.tsinghua.edu.cn/simple')
$Name = 'XCapture'
$Target = 'XCapture.exe'
$Py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

function Clear-Artifacts {
    foreach ($path in @('build', 'dist')) {
        if (Test-Path $path) { Remove-Item -Recurse -Force $path }
    }
    $spec = "$Name.spec"
    if (Test-Path $spec) { Remove-Item -Force $spec }
}

if ($Clean) {
    Clear-Artifacts
    Write-Host '已清理 build\ dist\ *.spec'
    exit 0
}

if (Test-Path $Py) {
    Write-Host '[1/4] 虚拟环境已存在。'
} else {
    Write-Host '[1/4] 创建虚拟环境...'
    $ok = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 -m venv .venv
        $ok = ($LASTEXITCODE -eq 0)
    }
    if (-not $ok) {
        & python -m venv .venv
        $ok = ($LASTEXITCODE -eq 0)
    }
    if (-not $ok -or -not (Test-Path $Py)) {
        Write-Host '[错误] 未找到 Python 3，请先安装 Python 3.9+。' -ForegroundColor Red
        exit 1
    }
}

Write-Host '[2/4] 安装构建依赖...'
& $Py -m pip install -q @PipArgs -U pip
& $Py -m pip install -q @PipArgs -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) {
    # 离线或镜像不可用时，只要本机已装好 PyInstaller 仍可继续打包
    Write-Host '[警告] 依赖安装失败（可能离线），检查 PyInstaller 是否可用...' -ForegroundColor Yellow
    & $Py -c "import PyInstaller" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] PyInstaller 不可用，请联网安装依赖后重试。' -ForegroundColor Red
        exit 1
    }
}

Write-Host '[3/4] 打包 exe...'
Clear-Artifacts
& $Py -m PyInstaller --noconfirm --onefile --noconsole `
    --name $Name --paths . `
    --hidden-import greenlet --hidden-import PIL.ImageTk `
    --collect-all playwright --collect-all ttkbootstrap `
    xcapture\__main__.py
if ($LASTEXITCODE -ne 0) {
    Write-Host '[错误] 打包失败。' -ForegroundColor Red
    exit 1
}

Write-Host '[4/4] 复制到项目根目录...'
Copy-Item -Path "dist\$Name.exe" -Destination $Target -Force
$item = Get-Item $Target
Write-Host ''
Write-Host ("完成: {0} ({1:N0} 字节)" -f $item.FullName, $item.Length) -ForegroundColor Green
exit 0
