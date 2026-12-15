# APK 自动工坊（APK Auto Builder）

**Windows 桌面端 GitHub 云端 APK 编译与自动下载工具** —— 无需在本地电脑安装 Android Studio、SDK、Gradle 或 Flutter，只需连接你的 GitHub 账号，即可自动识别仓库或本地项目类型、下发云端编译工作流、实时追踪进度，并在构建完成后自动下载经过完整性校验、可直接安装到 Android 手机的 `.apk` 文件。

---

## 一、核心功能

1. **双模式 GitHub 安全授权与凭据保护**
   - **Personal Access Token（推荐）**：支持 Fine-grained PAT 与 Classic PAT，自动检查权限范围。
   - **浏览器 OAuth 一键授权（Device Flow）**：输入你自己的 OAuth App Client ID，即可复制一次性授权码并自动打开浏览器完成授权。
   - **安全保护**：Token 仅存储在 Windows 系统凭据管理器（`keyring`）中，**绝不写入日志、普通配置文件或代码仓库**；日志自动脱敏。

2. **完整的仓库管理与本地项目上云**
   - 实时搜索、公开/私有筛选、分支切换、手动添加 `owner/repo`。
   - **上传本地项目到 GitHub**：可新建私有/公开仓库，或安全上传到已有仓库（自动忽略 `node_modules`、`.git`、`build`、`dist`、`.env`、`*.jks`/`*.keystore` 等敏感和冗余文件，不删除原有代码）。

3. **深度项目类型自动识别（支持根目录与子目录）**
   - **Android 原生（Kotlin / Java + Gradle）**：支持根目录或子目录（如 `android/`、`mobile/`），自动推断所需 JDK（11 / 17 / 21），兼容无 `gradlew` 时回退环境 Gradle。
   - **Flutter**：自动识别 `pubspec.yaml`，缺少 `android/` 时在云端自动补全并构建 APK。
   - **React Native / Expo**：支持 `npm` / `pnpm` / `yarn` 自动识别，Expo 无 `android/` 时自动执行 `expo prebuild`。
   - **Capacitor / Cordova / Ionic**：自动安装依赖、构建前端并执行原生打包。
   - **常见前端 Web 项目 / 纯静态 HTML 网页**：支持 Vite、React、Vue、Next 静态导出及纯 `index.html` 网页，在 GitHub Runner 临时目录中自动封装为可安装的 Capacitor APK，**绝不修改或污染原仓库源码**。
   - **不兼容引擎明确提示**：检测到 **Unity**（`ProjectSettings`）或 **Godot**（`project.godot`）时明确告知环境限制，不虚假承诺开箱构建。

4. **Debug 与 Release 签名支持**
   - 默认构建 **Debug APK**，可直接传至 Android 手机安装测试。
   - 支持 **Release APK**：界面内提供“配置 Release 签名”弹窗，选择 `.jks/.keystore` 证书并输入别名与密码，程序会在本地使用仓库公钥加密后写入 GitHub Actions Secrets（`ANDROID_KEYSTORE_BASE64` 等）。

5. **自动下载、APK 完整性校验与记录持久化**
   - 构建过程中自动切换为 10 秒快速轮询，实时展示当前执行步骤或失败步骤名称。
   - 构建成功后自动拉取产物、提取所有 `.apk` 文件并校验 ZIP 结构、`AndroidManifest.xml` 与 `classes.dex`/`resources.arsc`，计算 SHA-256。
   - 下载记录按仓库持久化保存，重启软件后不会重复下载，支持一键打开 APK 保存目录。

---

## 二、Windows 双击版（EXE）首次使用说明

### 获取单文件 EXE
1. 将本 `apk_auto_builder` 目录上传到你的 GitHub 仓库。
2. 在 GitHub 仓库页面点击 **Actions -> Build Windows EXE -> Run workflow**（或推送代码自动触发）。
3. 等待约 2~3 分钟后，在构建记录底部下载 **APKAutoBuilder-Windows-EXE** 压缩包，解压即可得到单文件 **`APKAutoBuilder.exe`**（无需安装 Python，直接双击运行）。
> 如果你本地已安装 Python 3.11+，也可以直接双击运行项目根目录下的 `build_exe.bat` 在本机生成 `dist\APKAutoBuilder.exe`。

### 首次操作步骤
1. 双击运行 **`APKAutoBuilder.exe`**。
2. 点击顶部 **“生成 Token”** 按钮前往 GitHub 创建 Fine-grained Token，授予目标仓库以下权限：
   - `Metadata`: Read
   - `Contents`: Read and write
   - `Actions`: Read and write
   - `Workflows`: Read and write
   - （如需云端签名 Release APK，额外授予 `Secrets`: Read and write）
3. 将 Token 粘贴到输入框并点击 **“连接 GitHub”**。
4. 在左侧选择目标仓库（或点击 **“上传本地项目”** 将本地源码传到 GitHub）。
5. 确认右侧识别出的项目类型与目录后，点击 **“安装 / 更新构建工作流”**，再点击 **“立即云端打包”**。
6. 等待云端编译完成，程序会自动下载并弹出提示，点击 **“打开保存目录”** 即可把 APK 传到手机安装。

---

## 三、目录结构

```text
apk_auto_builder/
├── main.py                              # 程序入口（DPI 适配、异常日志落盘）
├── requirements.txt                     # Python 依赖
├── APKAutoBuilder.spec                  # PyInstaller 单文件 EXE 打包配置
├── build_exe.bat                        # Windows 本地一键打包脚本
├── README.md                            # 使用说明
├── .gitignore
├── assets/
│   └── app_icon.ico                     # Windows 应用图标
├── app/
│   ├── __init__.py
│   ├── config.py                        # 配置持久化、下载记录、凭据存储、日志脱敏
│   ├── github_api.py                    # GitHub REST API、Device Flow、Secrets 加密上传
│   ├── detector.py                      # 多框架/子目录/包管理器/JDK 自动识别
│   ├── workflow.py                      # 云端多框架 APK 编译 GitHub Actions 模板
│   ├── apk_utils.py                     # APK 解压、ZIP/Manifest/DEX 完整性校验
│   └── gui.py                           # PySide6 中文桌面界面
├── tests/
│   └── test_all.py                      # 自动化单元测试与本地 HTTP 集成测试
└── .github/
    └── workflows/
        └── build-windows.yml            # GitHub Actions 自动测试并编译单文件 EXE
```

---

## 四、运行日志与排错
- 程序本地配置与下载历史位于：`%LOCALAPPDATA%\APKAutoBuilder\config.json`
- 运行与异常日志位于：`%LOCALAPPDATA%\APKAutoBuilder\logs\app.log`（所有日志均已自动过滤 GitHub Token）
- 若云端编译失败，可在主界面查看具体的失败步骤名称，或点击 **“查看云端日志”** 直接在浏览器打开 GitHub Actions 详细日志。
