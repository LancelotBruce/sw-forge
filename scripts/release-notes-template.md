# sw-forge {{TAG}}

由 `LancelotBruce/sw-forge` 的发布流水线从 tag `{{TAG}}` 自动构建的发行包。

## 包含文件

- sw-forge-{{TAG}}.zip：完整安装包（解压后运行 sw-forge\scripts\install.ps1）
- sw-forge-bundle.zip：最新稳定安装包别名，供根目录 install.ps1 一键安装使用
- sw-forge-{{VER}}.tgz 等五个 npm 包
- SHA256SUMS.txt：SHA-256 校验和

## 一键安装

在 PowerShell 中运行：

```powershell
irm https://raw.githubusercontent.com/LancelotBruce/sw-forge/main/install.ps1 | iex
```