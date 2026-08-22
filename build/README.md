# 打包便携版 exe

本目录提供了两个 PyInstaller 配置文件，用于把项目打包成单文件便携版 exe。

## 前置条件

1. 安装 Python 3.10 或更高版本。
2. 安装 PyInstaller：

   ```powershell
   pip install pyinstaller
   ```

## 打包 Ta 主应用

1. 在项目根目录（`app.py`、`index.html` 所在目录）执行：

   ```powershell
   pyinstaller build/TaPortable.spec
   ```

2. 生成的 exe 在 `dist/TaPortable.exe`。

## 打包微信聊天导出工具

1. 把 `export_tool/` 里的 `app.py`、`exporter.py`、`index.html`、`wcdb_key_tool_windows.py` 放到同一个工作目录。
2. 将 `WeChatExportTool.spec` 里的入口脚本名改为你的 `app.py`（或把 app.py 改名为 spec 中引用的名字）。
3. 执行：

   ```powershell
   pyinstaller WeChatExportTool.spec
   ```

## 说明

- 两个 spec 都设置了 `uac_admin=True`，生成的 exe 运行时需要管理员权限（读取微信数据需要）。
- 打包时 PyInstaller 会生成 `build/` 和 `dist/` 两个目录，已在 `.gitignore` 中排除。
