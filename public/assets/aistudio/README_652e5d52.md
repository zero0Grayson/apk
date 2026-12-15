# APK 自动工坊（APK Auto Builder）

Windows 桌面程序：连接 GitHub 仓库，自动安装构建工作流、监测提交、触发云端编译并下载 APK。

## 当前版本
v0.1 原型。支持：
- GitHub Personal Access Token 连接
- 列出当前账号可访问的仓库
- 为选中的仓库安装/更新 GitHub Actions 工作流
- 检测默认分支最新提交
- 查看最近一次 APK 构建状态
- 下载成功构建产生的 APK artifact
- Windows 凭据管理器保存 Token（通过 `keyring`）

## 首次使用
1. 安装 Python 3.11 或更高版本。
2. 在项目目录运行 `python -m pip install -r requirements.txt`。
3. 运行 `python main.py`。
4. 在 GitHub 创建 Fine-grained personal access token，选择目标仓库，并授予：
   - Metadata: Read
   - Contents: Read and write
   - Actions: Read and write
   - Workflows: Read and write
5. 将 Token 粘贴到程序中并连接。

也可以在 GitHub 网页端创建仓库并上传本项目文件；本项目包含 `.github/workflows/build-windows.yml`，可在 Windows runner 上生成 EXE。

## 项目识别与限制
工作流优先识别仓库根目录：
- 原生 Android：存在 `gradlew`，执行 `assembleDebug`。
- 常见 Web 项目：存在 `package.json`，执行构建并通过 Capacitor 封装 Android。

Web 项目需要能在无交互环境下完成 `npm install` 和 `npm run build`。需要后端服务、私有运行时密钥、复杂原生插件或特殊构建步骤的项目，可能需要额外配置。程序会下载 APK，不会自动修复任意项目代码。

## 重要
- GitHub Actions 使用量受 GitHub 账户套餐和仓库可见性配额约束。
- 默认生成 debug APK，适合测试和侧载安装；正式发布通常还需要签名配置。
- 不要把 API 密钥或其他秘密直接提交到仓库。需要时应配置 GitHub Actions Secrets。
