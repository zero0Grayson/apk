import base64
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .apk_utils import extract_and_save_apks, format_size, open_directory
from .config import AppConfig, CredentialStore, get_logs_dir, mask_secrets, setup_logging
from .detector import (
    PROJECT_TYPE_LABELS,
    DetectionReport,
    collect_uploadable_files,
    detect_local_dir,
    detect_remote_repo,
)
from .github_api import GitHubClient
from .workflow import WORKFLOW, WORKFLOW_PATH

logger = setup_logging()

HELP_HTML = """
<h3>APK 自动工坊 使用说明</h3>
<p>本工具连接你的 GitHub 账号，在 GitHub 云端（Actions）自动识别项目并编译成可安装到 Android 手机的 APK，编译完成后自动下载到本地。</p>

<h4>一、首次连接 GitHub（两种方式任选其一）</h4>
<ol>
  <li><b>方式 A：Personal Access Token（推荐，最简单）</b>
    <ul>
      <li>点击主界面“生成 Token”按钮前往 GitHub 创建 <b>Fine-grained personal access token</b>（或 Classic Token 勾选 <code>repo</code> 与 <code>workflow</code>）。</li>
      <li>Fine-grained Token 需授予权限：<code>Metadata: Read</code>、<code>Contents: Read and write</code>、<code>Actions: Read and write</code>、<code>Workflows: Read and write</code>（若需配置 Release 签名，还需 <code>Secrets: Read and write</code>）。</li>
      <li>粘贴 Token 点击“连接 GitHub”，Token 会加密保存在 Windows 凭据管理器中，不会写入普通文件或日志。</li>
    </ul>
  </li>
  <li><b>方式 B：浏览器 OAuth 授权（Device Flow）</b>
    <ul>
      <li>需在 GitHub Settings &gt; Developer settings &gt; OAuth Apps 创建一个开启 <b>Enable Device Flow</b> 的应用，填入 Client ID 后即可一键跳转浏览器完成授权。</li>
    </ul>
  </li>
</ol>

<h4>二、支持的项目类型</h4>
<ul>
  <li><b>Android 原生</b>：Kotlin / Java Gradle 工程（支持根目录或子目录，自动匹配 JDK 11 / 17 / 21）。</li>
  <li><b>Flutter</b>：自动拉取依赖并编译 APK（缺少 android 目录时自动补全）。</li>
  <li><b>React Native / Expo</b>：支持 npm / pnpm / yarn，Expo 自动执行 prebuild。</li>
  <li><b>Capacitor / Cordova / Ionic</b>：自动构建并生成 Android APK。</li>
  <li><b>前端 Web / 纯静态网页</b>：支持 Vue / React / Vite / Next 静态导出及纯 HTML/CSS/JS，自动用 Capacitor 临时封装为可安装 APK，不污染原仓库代码。</li>
  <li><b>Unity / Godot</b>：检测到后明确提示兼容性限制，不强行误导构建。</li>
</ul>

<h4>三、Debug 与 Release 签名</h4>
<ul>
  <li>默认构建 <b>Debug APK</b>，可直接传到 Android 手机侧载安装测试。</li>
  <li>需要正式签名版可点击“配置 Release 签名”，选择 <code>.jks / .keystore</code> 并加密上传至 GitHub Actions Secrets（密钥不会写入仓库文件）。</li>
</ul>
"""


class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self.fn())
        except Exception as exc:
            logger.exception("后台任务失败: %s", mask_secrets(str(exc)))
            self.failed.emit(mask_secrets(str(exc)))


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("首次使用指南与说明")
        self.resize(680, 560)
        layout = QVBoxLayout(self)
        view = QTextEdit()
        view.setReadOnly(True)
        view.setHtml(HELP_HTML)
        layout.addWidget(view)

        log_label = QLabel(f"本地错误日志目录：{get_logs_dir()}")
        log_label.setObjectName("muted")
        layout.addWidget(log_label)

        btns = QHBoxLayout()
        open_log_btn = QPushButton("打开日志目录")
        open_log_btn.clicked.connect(lambda: open_directory(get_logs_dir()))
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(open_log_btn)
        btns.addStretch()
        btns.addWidget(close_btn)
        layout.addLayout(btns)


class OAuthDeviceDialog(QDialog):
    """Real GitHub OAuth Device Flow dialog."""

    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self.token_result: Optional[str] = None
        self._cancelled = False
        self._workers: set[Worker] = set()
        self.setWindowTitle("GitHub 浏览器一键授权 (OAuth Device Flow)")
        self.resize(520, 310)

        layout = QVBoxLayout(self)
        tip = QLabel(
            "使用 GitHub Device Flow 无需 Client Secret，但需要一个启用了 Device Flow 的 GitHub OAuth App Client ID："
        )
        tip.setWordWrap(True)
        tip.setObjectName("muted")
        layout.addWidget(tip)

        form = QFormLayout()
        self.client_id_edit = QLineEdit(self.config.oauth_client_id)
        self.client_id_edit.setPlaceholderText("输入 OAuth App Client ID（例如 Ov23li...）")
        form.addRow("OAuth Client ID：", self.client_id_edit)
        layout.addLayout(form)

        self.code_label = QLabel("点击下方按钮获取 8 位一次性授权码")
        self.code_label.setStyleSheet(
            "font-size:18px;font-weight:700;padding:10px;background:#202530;border-radius:6px;"
        )
        self.code_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.code_label)

        self.status_label = QLabel("状态：等待发起授权")
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)

        btns = QHBoxLayout()
        self.new_app_btn = QPushButton("创建 OAuth App")
        self.new_app_btn.clicked.connect(
            lambda: webbrowser.open("https://github.com/settings/applications/new")
        )
        self.start_btn = QPushButton("获取授权码并打开浏览器")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.start_flow)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.cancel_flow)
        btns.addWidget(self.new_app_btn)
        btns.addStretch()
        btns.addWidget(self.start_btn)
        btns.addWidget(self.cancel_btn)
        layout.addLayout(btns)

    def _run_bg(self, fn: Callable[[], Any], on_done: Callable[[Any], None], on_err: Callable[[str], None]):
        w = Worker(fn)
        self._workers.add(w)
        w.done.connect(on_done)
        w.failed.connect(on_err)
        w.finished.connect(lambda: self._workers.discard(w))
        w.finished.connect(w.deleteLater)
        w.start()

    def start_flow(self) -> None:
        cid = self.client_id_edit.text().strip()
        if not cid:
            QMessageBox.warning(self, "需要 Client ID", "请先填写 GitHub OAuth App 的 Client ID。")
            return
        self.config.oauth_client_id = cid
        self.start_btn.setEnabled(False)
        self._cancelled = False
        self.status_label.setText("状态：正在向 GitHub 申请授权码...")

        def req_code():
            return GitHubClient.request_device_code(cid, scope="repo workflow")

        def on_code(data: Dict[str, Any]):
            user_code = data["user_code"]
            verify_url = data.get("verification_uri") or "https://github.com/login/device"
            device_code = data["device_code"]
            interval = int(data.get("interval") or 5)
            expires_in = int(data.get("expires_in") or 600)

            QApplication.clipboard().setText(user_code)
            self.code_label.setText(f"授权码：{user_code}（已复制）")
            self.status_label.setText("状态：已打开浏览器，请在网页中粘贴授权码并确认授权...")
            webbrowser.open(verify_url)

            def poll():
                return GitHubClient.poll_device_token(
                    cid,
                    device_code,
                    interval=interval,
                    timeout_sec=expires_in,
                    stop_check=lambda: self._cancelled,
                )

            def on_token(tok: str):
                self.token_result = tok
                self.accept()

            def on_poll_err(err: str):
                self.start_btn.setEnabled(True)
                self.status_label.setText(f"状态：{err}")

            self._run_bg(poll, on_token, on_poll_err)

        def on_err(err: str):
            self.start_btn.setEnabled(True)
            self.status_label.setText(f"状态：{err}")
            QMessageBox.critical(self, "授权失败", err)

        self._run_bg(req_code, on_code, on_err)

    def cancel_flow(self) -> None:
        self._cancelled = True
        self.reject()


class SigningDialog(QDialog):
    """Encrypts and uploads Android Release Keystore secrets to GitHub Actions Secrets."""

    def __init__(self, client: GitHubClient, owner: str, repo: str, parent=None):
        super().__init__(parent)
        self.client = client
        self.owner = owner
        self.repo = repo
        self._workers: set[Worker] = set()
        self.setWindowTitle(f"Release 签名配置 - {owner}/{repo}")
        self.resize(540, 340)

        layout = QVBoxLayout(self)
        info = QLabel(
            "签名证书与密码将使用仓库公钥在本地加密后写入 GitHub Actions Secrets，"
            "绝不会写入代码仓库或本地配置文件。"
        )
        info.setWordWrap(True)
        info.setObjectName("muted")
        layout.addWidget(info)

        self.existing_label = QLabel("正在检查仓库已配置的签名 Secrets...")
        layout.addWidget(self.existing_label)

        form = QFormLayout()
        ks_row = QHBoxLayout()
        self.ks_path = QLineEdit()
        self.ks_path.setPlaceholderText("选择 .jks 或 .keystore 证书文件")
        browse_btn = QPushButton("选择文件")
        browse_btn.clicked.connect(self.choose_keystore)
        ks_row.addWidget(self.ks_path, 1)
        ks_row.addWidget(browse_btn)
        form.addRow("Keystore 文件：", ks_row)

        self.ks_pass = QLineEdit()
        self.ks_pass.setEchoMode(QLineEdit.Password)
        form.addRow("Keystore 密码：", self.ks_pass)

        self.key_alias = QLineEdit()
        form.addRow("Key Alias：", self.key_alias)

        self.key_pass = QLineEdit()
        self.key_pass.setEchoMode(QLineEdit.Password)
        self.key_pass.setPlaceholderText("留空则默认与 Keystore 密码一致")
        form.addRow("Key 密码：", self.key_pass)
        layout.addLayout(form)

        btns = QHBoxLayout()
        self.save_btn = QPushButton("加密并上传到 GitHub Secrets")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self.upload_secrets)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(self.save_btn)
        btns.addWidget(close_btn)
        layout.addLayout(btns)

        self.refresh_existing()

    def _run_bg(self, fn, on_done, on_err):
        w = Worker(fn)
        self._workers.add(w)
        w.done.connect(on_done)
        w.failed.connect(on_err)
        w.finished.connect(lambda: self._workers.discard(w))
        w.finished.connect(w.deleteLater)
        w.start()

    def refresh_existing(self) -> None:
        self._run_bg(
            lambda: self.client.list_repo_secrets(self.owner, self.repo),
            lambda names: self.existing_label.setText(
                "已检测到 Secrets：" + (
                    ", ".join(n for n in names if n.startswith("ANDROID_")) or "暂无 ANDROID_* 签名配置"
                )
            ),
            lambda err: self.existing_label.setText(f"无法读取 Secrets（需 Secrets 权限）：{err}"),
        )

    def choose_keystore(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择 Android Keystore 文件", "", "Keystore (*.jks *.keystore);;所有文件 (*.*)"
        )
        if file_path:
            self.ks_path.setText(file_path)

    def upload_secrets(self) -> None:
        ks = Path(self.ks_path.text().strip())
        ks_pass = self.ks_pass.text()
        alias = self.key_alias.text().strip()
        key_pass = self.key_pass.text() or ks_pass
        if not ks.is_file():
            QMessageBox.warning(self, "缺少证书", "请选择有效的 Keystore 文件。")
            return
        if not ks_pass or not alias:
            QMessageBox.warning(self, "参数不完整", "请填写 Keystore 密码和 Key Alias。")
            return

        self.save_btn.setEnabled(False)
        b64_ks = base64.b64encode(ks.read_bytes()).decode("ascii")

        def task():
            self.client.put_repo_secret(self.owner, self.repo, "ANDROID_KEYSTORE_BASE64", b64_ks)
            self.client.put_repo_secret(self.owner, self.repo, "ANDROID_KEYSTORE_PASSWORD", ks_pass)
            self.client.put_repo_secret(self.owner, self.repo, "ANDROID_KEY_ALIAS", alias)
            self.client.put_repo_secret(self.owner, self.repo, "ANDROID_KEY_PASSWORD", key_pass)
            return True

        def ok(_):
            self.save_btn.setEnabled(True)
            QMessageBox.information(self, "配置成功", "签名证书已加密上传到 GitHub Actions Secrets。")
            self.accept()

        def err(msg: str):
            self.save_btn.setEnabled(True)
            QMessageBox.critical(self, "上传失败", msg)

        self._run_bg(task, ok, err)


class UploadLocalProjectDialog(QDialog):
    """Scans a local folder, previews project type & safety skips, and uploads to GitHub."""

    def __init__(self, client: GitHubClient, repos: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.client = client
        self.repos = repos
        self.created_or_updated_repo: Optional[Dict[str, Any]] = None
        self._workers: set[Worker] = set()
        self._upload_files: List[str] = []
        self.setWindowTitle("本地项目上传到 GitHub 并准备编译")
        self.resize(620, 460)

        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("选择本地项目目录（Android / Flutter / RN / Web / 静态网页）")
        pick_btn = QPushButton("选择本地目录")
        pick_btn.clicked.connect(self.pick_folder)
        row.addWidget(self.folder_edit, 1)
        row.addWidget(pick_btn)
        layout.addLayout(row)

        self.scan_preview = QTextEdit()
        self.scan_preview.setReadOnly(True)
        self.scan_preview.setMaximumHeight(160)
        self.scan_preview.setPlainText("请选择项目目录以自动识别类型并检查敏感文件...")
        layout.addWidget(self.scan_preview)

        target_group = QGroupBox("目标 GitHub 仓库")
        form = QFormLayout(target_group)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("创建全新的 GitHub 仓库（推荐，安全不覆盖已有代码）", "new")
        self.mode_combo.addItem("上传到已有仓库（仅新增/更新选定文件，不删除其他文件）", "existing")
        self.mode_combo.currentIndexChanged.connect(self._toggle_mode)
        form.addRow("上传方式：", self.mode_combo)

        self.new_name = QLineEdit()
        self.new_name.setPlaceholderText("输入新仓库英文名，如 my-android-app")
        form.addRow("新仓库名称：", self.new_name)

        self.private_chk = QCheckBox("设为私有仓库 (Private)")
        self.private_chk.setChecked(True)
        form.addRow("", self.private_chk)

        self.existing_combo = QComboBox()
        for r in repos:
            self.existing_combo.addItem(r["full_name"], r)
        self.existing_combo.setVisible(False)
        form.addRow("选择已有仓库：", self.existing_combo)
        layout.addWidget(target_group)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        layout.addWidget(self.progress)

        btns = QHBoxLayout()
        self.upload_btn = QPushButton("确认上传到 GitHub")
        self.upload_btn.setObjectName("primary")
        self.upload_btn.clicked.connect(self.start_upload)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(self.upload_btn)
        btns.addWidget(cancel_btn)
        layout.addLayout(btns)

    def _toggle_mode(self) -> None:
        is_new = self.mode_combo.currentData() == "new"
        self.new_name.setVisible(is_new)
        self.private_chk.setVisible(is_new)
        self.existing_combo.setVisible(not is_new)

    def pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择本地项目文件夹")
        if not folder:
            return
        self.folder_edit.setText(folder)
        report = detect_local_dir(folder)
        files, skipped = collect_uploadable_files(folder)
        self._upload_files = files
        if not self.new_name.text().strip():
            self.new_name.setText(Path(folder).name.replace(" ", "-"))

        lines = [
            f"识别项目类型：{report.primary.label}",
            f"识别工作目录：{report.primary.working_dir}",
            f"待上传文件数：{len(files)} 个（已自动忽略 node_modules/.git/build 等目录）",
        ]
        for n in report.primary.notes:
            lines.append("• " + n)
        for w in report.primary.warnings:
            lines.append("⚠ " + w)
        if skipped:
            lines.append("🛡 已自动跳过以下敏感/超大文件：" + ", ".join(skipped[:10]))
        self.scan_preview.setPlainText("\n".join(lines))

    def start_upload(self) -> None:
        folder = self.folder_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的本地项目目录。")
            return
        if not self._upload_files:
            QMessageBox.warning(self, "提示", "目录中没有检测到可上传的源码文件。")
            return

        is_new = self.mode_combo.currentData() == "new"
        if is_new:
            repo_name = self.new_name.text().strip()
            if not repo_name:
                QMessageBox.warning(self, "提示", "请输入新仓库名称。")
                return
        else:
            repo_obj = self.existing_combo.currentData()
            if not repo_obj:
                QMessageBox.warning(self, "提示", "请选择一个已有仓库。")
                return
            if (
                QMessageBox.question(
                    self,
                    "确认上传到已有仓库",
                    f"即将把 {len(self._upload_files)} 个文件提交到 {repo_obj['full_name']} 的默认分支。\n"
                    "程序不会删除仓库中的其他文件，但同名文件将被更新。是否继续？",
                )
                != QMessageBox.Yes
            ):
                return

        self.upload_btn.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.show()

        def task():
            if is_new:
                target = self.client.create_repo(
                    self.new_name.text().strip(),
                    private=self.private_chk.isChecked(),
                    description="Uploaded via APK Auto Builder",
                )
            else:
                target = self.existing_combo.currentData()
            owner = target["owner"]["login"]
            name = target["name"]
            branch = target.get("default_branch") or "main"
            self.client.upload_local_project(
                owner,
                name,
                branch,
                Path(folder),
                self._upload_files,
                commit_message="Upload project via APK Auto Builder",
            )
            return self.client.repo(owner, name)

        w = Worker(task)
        self._workers.add(w)

        def on_done(repo_obj: Dict[str, Any]):
            self.progress.hide()
            self.upload_btn.setEnabled(True)
            self.created_or_updated_repo = repo_obj
            QMessageBox.information(
                self, "上传成功", f"项目已上传到 {repo_obj['full_name']}，即将自动选中该仓库。"
            )
            self.accept()

        def on_err(err: str):
            self.progress.hide()
            self.upload_btn.setEnabled(True)
            QMessageBox.critical(self, "上传失败", err)

        w.done.connect(on_done)
        w.failed.connect(on_err)
        w.finished.connect(lambda: self._workers.discard(w))
        w.finished.connect(w.deleteLater)
        w.start()


class MainWindow(QMainWindow):
    def __init__(self, config: Optional[AppConfig] = None):
        super().__init__()
        self.config = config or AppConfig()
        self.setWindowTitle("APK 自动工坊")
        self.resize(1180, 780)

        self.client: Optional[GitHubClient] = None
        self.repos: List[Dict[str, Any]] = []
        self.filtered_repos: List[Dict[str, Any]] = []
        self.selected: Optional[Dict[str, Any]] = None
        self.current_report: Optional[DetectionReport] = None
        self.latest_run: Optional[Dict[str, Any]] = None
        self.last_sha: Optional[str] = None
        self._selection_gen = 0
        self._poll_inflight = False
        self._download_inflight = False
        self._workers: set[Worker] = set()

        self.output_dir = self.config.output_dir
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

        self._apply_styles()
        self._build_ui()
        self._setup_timers()
        self._restore_saved_state()

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background:#151820; color:#e8eaf0; font-size:13.5px; }
            QGroupBox { border:1px solid #303744; border-radius:9px; margin-top:10px; padding:12px; font-weight:600; }
            QGroupBox::title { subcontrol-origin: margin; left:12px; padding:0 6px; color:#9ba7bd; }
            QLineEdit, QListWidget, QTextEdit, QComboBox {
                background:#1e232e; border:1px solid #364052; border-radius:6px; padding:7px 9px; color:#f0f2f6;
            }
            QListWidget::item { padding:7px 6px; border-radius:4px; }
            QListWidget::item:selected { background:#2563eb; color:#ffffff; }
            QPushButton { background:#2d3646; border:0; border-radius:7px; padding:8px 14px; color:white; }
            QPushButton:hover { background:#3d4d66; }
            QPushButton:disabled { background:#232833; color:#697282; }
            QPushButton#primary { background:#2563eb; font-weight:600; }
            QPushButton#primary:hover { background:#1d4ed8; }
            QPushButton#success { background:#15803d; font-weight:600; }
            QPushButton#success:hover { background:#166534; }
            QPushButton#danger { background:#991b1b; }
            QPushButton#danger:hover { background:#b91c1c; }
            QLabel#muted { color:#9ba7bd; font-weight:400; }
            QTabWidget::pane { border:1px solid #303744; border-radius:7px; }
            QTabBar::tab { background:#1e232e; padding:8px 14px; border-top-left-radius:6px; border-top-right-radius:6px; }
            QTabBar::tab:selected { background:#2d3646; color:white; font-weight:600; }
            """
        )

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)

        # Header
        header = QHBoxLayout()
        title = QLabel("APK 自动工坊")
        title.setStyleSheet("font-size:24px;font-weight:700;")
        header.addWidget(title)
        subtitle = QLabel("GitHub 云端 Android 自动编译与 APK 获取工具")
        subtitle.setObjectName("muted")
        header.addWidget(subtitle)
        header.addStretch()
        self.user_label = QLabel("未连接 GitHub")
        self.user_label.setObjectName("muted")
        header.addWidget(self.user_label)
        help_btn = QPushButton("首次使用指南")
        help_btn.clicked.connect(lambda: HelpDialog(self).exec())
        header.addWidget(help_btn)
        outer.addLayout(header)

        # Auth box
        auth = QGroupBox("GitHub 账号授权与连接")
        auth_v = QVBoxLayout(auth)
        auth_l = QHBoxLayout()
        self.token = QLineEdit()
        self.token.setPlaceholderText("粘贴 GitHub Fine-grained / Classic Personal Access Token")
        self.token.setEchoMode(QLineEdit.Password)
        self.token_toggle = QPushButton("显示")
        self.token_toggle.setCheckable(True)
        self.token_toggle.toggled.connect(
            lambda checked: (
                self.token.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password),
                self.token_toggle.setText("隐藏" if checked else "显示"),
            )
        )
        self.connect_btn = QPushButton("连接 GitHub")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.clicked.connect(self.connect_github)
        self.oauth_btn = QPushButton("浏览器 OAuth 授权")
        self.oauth_btn.clicked.connect(self.open_oauth_dialog)
        self.pat_help_btn = QPushButton("生成 Token")
        self.pat_help_btn.setToolTip(
            "需授权 Metadata(Read)、Contents/Actions/Workflows(Read and write)"
        )
        self.pat_help_btn.clicked.connect(
            lambda: webbrowser.open("https://github.com/settings/personal-access-tokens/new")
        )
        self.logout_btn = QPushButton("退出/清除凭据")
        self.logout_btn.setObjectName("danger")
        self.logout_btn.clicked.connect(self.logout_github)
        auth_l.addWidget(self.token, 1)
        auth_l.addWidget(self.token_toggle)
        auth_l.addWidget(self.connect_btn)
        auth_l.addWidget(self.oauth_btn)
        auth_l.addWidget(self.pat_help_btn)
        auth_l.addWidget(self.logout_btn)
        auth_v.addLayout(auth_l)

        auth_opt = QHBoxLayout()
        self.auto_connect_chk = QCheckBox("启动时自动使用系统凭据管理器中的 Token 连接")
        self.auto_connect_chk.setChecked(self.config.auto_connect)
        self.auto_connect_chk.toggled.connect(self._on_auto_connect_changed)
        self.scope_label = QLabel("凭据存储：仅保存在系统安全凭据库，绝不写入日志或仓库")
        self.scope_label.setObjectName("muted")
        auth_opt.addWidget(self.auto_connect_chk)
        auth_opt.addStretch()
        auth_opt.addWidget(self.scope_label)
        auth_v.addLayout(auth_opt)
        outer.addWidget(auth)

        # Main Splitter
        splitter = QSplitter(Qt.Horizontal)

        # Left: Repo Management
        left_w = QWidget()
        left = QVBoxLayout(left_w)
        left.setContentsMargins(0, 0, 6, 0)
        left_top = QHBoxLayout()
        left_top.addWidget(QLabel("GitHub 仓库列表"))
        left_top.addStretch()
        self.repo_count_label = QLabel("0 个")
        self.repo_count_label.setObjectName("muted")
        left_top.addWidget(self.repo_count_label)
        left.addLayout(left_top)

        filter_row = QHBoxLayout()
        self.repo_search = QLineEdit()
        self.repo_search.setPlaceholderText("搜索仓库名...")
        self.repo_search.textChanged.connect(self.apply_repo_filter)
        self.vis_filter = QComboBox()
        self.vis_filter.addItem("全部", "all")
        self.vis_filter.addItem("私有", "private")
        self.vis_filter.addItem("公开", "public")
        self.vis_filter.currentIndexChanged.connect(self.apply_repo_filter)
        filter_row.addWidget(self.repo_search, 1)
        filter_row.addWidget(self.vis_filter)
        left.addLayout(filter_row)

        self.repo_list = QListWidget()
        self.repo_list.currentRowChanged.connect(self.select_repo)
        left.addWidget(self.repo_list, 1)

        repo_btns = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新列表")
        self.refresh_btn.clicked.connect(self.load_repos)
        self.add_repo_btn = QPushButton("手动添加仓库")
        self.add_repo_btn.clicked.connect(self.add_manual_repo)
        self.upload_local_btn = QPushButton("上传本地项目")
        self.upload_local_btn.clicked.connect(self.open_upload_dialog)
        repo_btns.addWidget(self.refresh_btn)
        repo_btns.addWidget(self.add_repo_btn)
        repo_btns.addWidget(self.upload_local_btn)
        left.addLayout(repo_btns)
        splitter.addWidget(left_w)

        # Right: Workspace & Build Controls
        right_w = QWidget()
        right = QVBoxLayout(right_w)
        right.setContentsMargins(6, 0, 0, 0)

        # Repo title + branch bar
        top_info = QHBoxLayout()
        self.repo_title = QLabel("请选择一个仓库")
        self.repo_title.setStyleSheet("font-size:19px;font-weight:700;")
        top_info.addWidget(self.repo_title, 1)
        top_info.addWidget(QLabel("分支："))
        self.branch_combo = QComboBox()
        self.branch_combo.setMinimumWidth(130)
        self.branch_combo.currentIndexChanged.connect(self.on_branch_changed)
        top_info.addWidget(self.branch_combo)
        self.rescan_btn = QPushButton("扫描项目类型")
        self.rescan_btn.clicked.connect(self.scan_selected_repo)
        top_info.addWidget(self.rescan_btn)
        self.open_repo_btn = QPushButton("GitHub 主页")
        self.open_repo_btn.clicked.connect(self.open_repo_web)
        top_info.addWidget(self.open_repo_btn)
        right.addLayout(top_info)

        self.repo_info = QLabel("连接 GitHub 后选择需要打包的仓库，或点击左下角“上传本地项目”。")
        self.repo_info.setObjectName("muted")
        self.repo_info.setWordWrap(True)
        right.addWidget(self.repo_info)

        # Project Detection & Build Config
        cfg_box = QGroupBox("项目自动识别与云端构建配置")
        cfg_v = QVBoxLayout(cfg_box)

        self.detect_summary = QLabel("等待选择仓库并扫描...")
        self.detect_summary.setWordWrap(True)
        cfg_v.addWidget(self.detect_summary)

        row_cand = QHBoxLayout()
        row_cand.addWidget(QLabel("识别候选："))
        self.cand_combo = QComboBox()
        self.cand_combo.currentIndexChanged.connect(self.on_candidate_selected)
        row_cand.addWidget(self.cand_combo, 1)
        self.wf_badge = QLabel("工作流：未知")
        self.wf_badge.setObjectName("muted")
        row_cand.addWidget(self.wf_badge)
        cfg_v.addLayout(row_cand)

        row_opts = QHBoxLayout()
        row_opts.addWidget(QLabel("类型："))
        self.type_combo = QComboBox()
        self.type_combo.addItem("自动识别", "auto")
        for k, v in PROJECT_TYPE_LABELS.items():
            if not k.startswith("unsupported_") and k != "unknown":
                self.type_combo.addItem(v, k)
        row_opts.addWidget(self.type_combo, 1)

        row_opts.addWidget(QLabel("目录："))
        self.workdir_edit = QLineEdit(".")
        self.workdir_edit.setMaximumWidth(150)
        self.workdir_edit.setPlaceholderText("根目录填 .")
        row_opts.addWidget(self.workdir_edit)

        row_opts.addWidget(QLabel("包管理："))
        self.pm_combo = QComboBox()
        for pm in ("auto", "npm", "pnpm", "yarn"):
            self.pm_combo.addItem("自动" if pm == "auto" else pm, pm)
        row_opts.addWidget(self.pm_combo)

        row_opts.addWidget(QLabel("JDK："))
        self.java_combo = QComboBox()
        for jv in ("auto", "17", "11", "21"):
            self.java_combo.addItem("自动" if jv == "auto" else f"JDK {jv}", jv)
        row_opts.addWidget(self.java_combo)
        cfg_v.addLayout(row_opts)

        row_mode = QHBoxLayout()
        row_mode.addWidget(QLabel("打包模式："))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Debug APK（免签名直接安装测试）", "debug")
        self.mode_combo.addItem("Release APK（正式版，需配置签名）", "release")
        row_mode.addWidget(self.mode_combo)
        self.signing_btn = QPushButton("配置 Release 签名")
        self.signing_btn.clicked.connect(self.open_signing_dialog)
        row_mode.addWidget(self.signing_btn)
        row_mode.addStretch()
        self.auto_dl_chk = QCheckBox("编译成功后自动下载 APK")
        self.auto_dl_chk.setChecked(self.config.auto_download)
        self.auto_dl_chk.toggled.connect(self._on_auto_download_changed)
        row_mode.addWidget(self.auto_dl_chk)
        cfg_v.addLayout(row_mode)
        right.addWidget(cfg_box)

        # Action Buttons
        actions = QHBoxLayout()
        self.install_btn = QPushButton("安装 / 更新构建工作流")
        self.install_btn.clicked.connect(self.install_workflow)
        self.build_btn = QPushButton("立即云端打包")
        self.build_btn.setObjectName("primary")
        self.build_btn.clicked.connect(self.start_build)
        self.download_btn = QPushButton("手动下载最新 APK")
        self.download_btn.setObjectName("success")
        self.download_btn.clicked.connect(lambda: self.download_apk(auto_run_id=None))
        self.check_now_btn = QPushButton("刷新构建状态")
        self.check_now_btn.clicked.connect(lambda: self.check_updates(force=True))
        self.open_run_btn = QPushButton("查看云端日志")
        self.open_run_btn.clicked.connect(self.open_latest_run_web)
        actions.addWidget(self.install_btn)
        actions.addWidget(self.build_btn)
        actions.addWidget(self.download_btn)
        actions.addWidget(self.check_now_btn)
        actions.addWidget(self.open_run_btn)
        right.addLayout(actions)

        # Status & progress
        self.status = QLabel("状态：等待连接 GitHub")
        self.status.setStyleSheet("font-size:15px;font-weight:700;padding:4px 0;")
        right.addWidget(self.status)
        self.step_detail = QLabel("")
        self.step_detail.setObjectName("muted")
        self.step_detail.setWordWrap(True)
        right.addWidget(self.step_detail)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        right.addWidget(self.progress)

        # Tabs: Logs & Download History
        tabs = QTabWidget()
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        tabs.addTab(self.log, "操作与构建日志")

        hist_w = QWidget()
        hist_l = QVBoxLayout(hist_w)
        self.history_list = QListWidget()
        self.history_list.itemDoubleClicked.connect(self._open_history_item)
        hist_l.addWidget(self.history_list, 1)
        hist_btns = QHBoxLayout()
        open_sel_btn = QPushButton("打开所选 APK 所在目录")
        open_sel_btn.clicked.connect(self._open_selected_history)
        hist_btns.addStretch()
        hist_btns.addWidget(open_sel_btn)
        hist_l.addLayout(hist_btns)
        tabs.addTab(hist_w, "已下载 APK 记录")
        right.addWidget(tabs, 1)

        # Output dir bar
        outrow = QHBoxLayout()
        self.out_label = QLabel()
        self.out_label.setObjectName("muted")
        self._update_output_label()
        choose_out = QPushButton("更改目录")
        choose_out.clicked.connect(self.choose_output)
        open_out = QPushButton("打开保存目录")
        open_out.clicked.connect(lambda: open_directory(self.output_dir))
        outrow.addWidget(self.out_label, 1)
        outrow.addWidget(choose_out)
        outrow.addWidget(open_out)
        right.addLayout(outrow)

        splitter.addWidget(right_w)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        outer.addWidget(splitter, 1)

        self._set_repo_actions_enabled(False)

    def _setup_timers(self) -> None:
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.check_updates(force=False))
        self.timer.start(int(self.config.data.get("poll_idle_sec", 30)) * 1000)

    def _restore_saved_state(self) -> None:
        self._refresh_history_list()
        saved = CredentialStore.get_token()
        if saved:
            self.token.setText(saved)
            self.log_line("已从系统安全凭据存储读取此前保存的 GitHub Token。")
            if self.config.auto_connect:
                QTimer.singleShot(200, self.connect_github)

    def _on_auto_connect_changed(self, checked: bool) -> None:
        self.config.auto_connect = checked

    def _on_auto_download_changed(self, checked: bool) -> None:
        self.config.auto_download = checked

    def _update_output_label(self) -> None:
        self.out_label.setText(f"APK 保存位置：{self.output_dir}")

    def _set_repo_actions_enabled(self, enabled: bool) -> None:
        for btn in (
            self.branch_combo,
            self.rescan_btn,
            self.open_repo_btn,
            self.install_btn,
            self.build_btn,
            self.download_btn,
            self.check_now_btn,
            self.signing_btn,
        ):
            btn.setEnabled(enabled)
        self.open_run_btn.setEnabled(enabled and self.latest_run is not None)

    def log_line(self, text: str) -> None:
        safe = mask_secrets(text)
        self.log.append(f"[{datetime.now().strftime('%H:%M:%S')}] {safe}")
        logger.info(safe)

    def run_task(
        self,
        fn: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_error: Optional[Callable[[str], None]] = None,
        show_busy: bool = True,
    ) -> None:
        if show_busy:
            self.progress.show()
        w = Worker(fn)
        self._workers.add(w)

        def _done(res: Any) -> None:
            if show_busy and len(self._workers) <= 1:
                self.progress.hide()
            on_success(res)

        def _fail(err: str) -> None:
            if show_busy and len(self._workers) <= 1:
                self.progress.hide()
            if on_error:
                on_error(err)
            else:
                self.status.setText("状态：操作失败")
                self.log_line("错误：" + err)
                QMessageBox.critical(self, "操作失败", err)

        w.done.connect(_done)
        w.failed.connect(_fail)
        w.finished.connect(lambda: self._workers.discard(w))
        w.finished.connect(lambda: self.progress.hide() if not self._workers else None)
        w.finished.connect(w.deleteLater)
        w.start()

    # ---------- Auth ----------

    def connect_github(self) -> None:
        token = self.token.text().strip()
        if not token:
            QMessageBox.warning(self, "需要 Token", "请先粘贴 GitHub Token 或使用浏览器 OAuth 授权。")
            return
        self.connect_btn.setEnabled(False)
        self.status.setText("状态：正在验证 GitHub 凭据...")

        def task():
            c = GitHubClient(token)
            info = c.inspect_auth()
            return c, info, token

        def done(res):
            self.connect_btn.setEnabled(True)
            c, info, raw_tok = res
            self.client = c
            CredentialStore.set_token(raw_tok)
            login = info["user"].get("login", "未知用户")
            scopes = info.get("scopes") or "Fine-grained PAT"
            self.user_label.setText(f"已连接：{login}")
            self.scope_label.setText(f"权限范围：{scopes}")
            self.status.setText(f"状态：GitHub 已连接（{login}）")
            self.log_line(f"GitHub 连接成功：{login}（权限：{scopes}）")
            self.load_repos()

        def err(msg: str):
            self.connect_btn.setEnabled(True)
            self.status.setText("状态：GitHub 连接失败")
            self.log_line("连接失败：" + msg)
            QMessageBox.critical(self, "连接失败", msg)

        self.run_task(task, done, err)

    def open_oauth_dialog(self) -> None:
        dlg = OAuthDeviceDialog(self.config, self)
        if dlg.exec() == QDialog.Accepted and dlg.token_result:
            self.token.setText(dlg.token_result)
            self.connect_github()

    def logout_github(self) -> None:
        CredentialStore.clear_token()
        self.client = None
        self.repos = []
        self.filtered_repos = []
        self.selected = None
        self.current_report = None
        self.latest_run = None
        self.last_sha = None
        self.token.clear()
        self.repo_list.clear()
        self.user_label.setText("未连接 GitHub")
        self.scope_label.setText("已清除本地凭据")
        self.status.setText("状态：已退出 GitHub 登录")
        self._set_repo_actions_enabled(False)
        self.log_line("已退出登录并从系统凭据管理器删除 Token。")

    # ---------- Repos ----------

    def load_repos(self) -> None:
        if not self.client:
            QMessageBox.warning(self, "提示", "请先连接 GitHub。")
            return
        self.refresh_btn.setEnabled(False)

        def task():
            items = self.client.repos()
            seen = {r["full_name"] for r in items}
            for full in self.config.get_manual_repos():
                if full not in seen and "/" in full:
                    ow, rp = full.split("/", 1)
                    try:
                        items.append(self.client.repo(ow, rp))
                    except Exception:
                        pass
            return items

        def done(repos: List[Dict[str, Any]]):
            self.refresh_btn.setEnabled(True)
            self.repos = repos
            self.apply_repo_filter()
            self.log_line(f"已载入 {len(repos)} 个仓库。")

        def err(msg: str):
            self.refresh_btn.setEnabled(True)
            QMessageBox.critical(self, "加载仓库失败", msg)

        self.run_task(task, done, err)

    def apply_repo_filter(self) -> None:
        kw = self.repo_search.text().strip().lower()
        vis = self.vis_filter.currentData()
        self.filtered_repos = []
        for r in self.repos:
            if kw and kw not in r["full_name"].lower():
                continue
            if vis == "private" and not r.get("private"):
                continue
            if vis == "public" and r.get("private"):
                continue
            self.filtered_repos.append(r)

        current_name = self.selected["full_name"] if self.selected else None
        self.repo_list.blockSignals(True)
        self.repo_list.clear()
        selected_row = -1
        for idx, r in enumerate(self.filtered_repos):
            icon = "🔒" if r.get("private") else "🌐"
            item = QListWidgetItem(f"{icon}  {r['full_name']}")
            item.setData(Qt.UserRole, r)
            self.repo_list.addItem(item)
            if current_name and r["full_name"] == current_name:
                selected_row = idx
        if selected_row >= 0:
            self.repo_list.setCurrentRow(selected_row)
        self.repo_list.blockSignals(False)
        self.repo_count_label.setText(f"{len(self.filtered_repos)} 个")

    def add_manual_repo(self) -> None:
        if not self.client:
            QMessageBox.warning(self, "提示", "请先连接 GitHub。")
            return
        text, ok = QInputDialog.getText(
            self, "手动添加仓库", "输入仓库完整路径（格式：owner/repo）："
        )
        if not ok or not text.strip():
            return
        full = text.strip().strip("/")
        if "/" not in full:
            QMessageBox.warning(self, "格式错误", "请使用 owner/repo 格式。")
            return
        owner, name = full.split("/", 1)
        self.run_task(
            lambda: self.client.repo(owner, name),
            lambda r: self._on_manual_repo_added(r),
        )

    def _on_manual_repo_added(self, repo_obj: Dict[str, Any]) -> None:
        self.config.add_manual_repo(repo_obj["full_name"])
        if all(x["full_name"] != repo_obj["full_name"] for x in self.repos):
            self.repos.insert(0, repo_obj)
        self.apply_repo_filter()
        self._select_repo_by_name(repo_obj["full_name"])

    def open_upload_dialog(self) -> None:
        if not self.client:
            QMessageBox.warning(self, "提示", "请先连接 GitHub。")
            return
        dlg = UploadLocalProjectDialog(self.client, self.repos, self)
        if dlg.exec() == QDialog.Accepted and dlg.created_or_updated_repo:
            new_r = dlg.created_or_updated_repo
            self.repos = [r for r in self.repos if r["full_name"] != new_r["full_name"]]
            self.repos.insert(0, new_r)
            self.apply_repo_filter()
            self._select_repo_by_name(new_r["full_name"])

    def _select_repo_by_name(self, full_name: str) -> None:
        for i in range(self.repo_list.count()):
            item = self.repo_list.item(i)
            if item.data(Qt.UserRole)["full_name"] == full_name:
                self.repo_list.setCurrentRow(i)
                break

    def select_repo(self, row: int) -> None:
        if row < 0 or row >= self.repo_list.count():
            return
        self._selection_gen += 1
        gen = self._selection_gen
        self.selected = self.repo_list.item(row).data(Qt.UserRole)
        self.current_report = None
        self.latest_run = None
        self.last_sha = None
        self._set_repo_actions_enabled(True)

        r = self.selected
        self.repo_title.setText(r["full_name"])
        default_br = r.get("default_branch") or "main"
        self.repo_info.setText(
            f"默认分支：{default_br} | 可见性：{'私有' if r.get('private') else '公开'} | "
            f"最近更新：{r.get('updated_at', '未知')}"
        )
        self.status.setText("状态：正在加载分支与扫描项目结构...")
        self.step_detail.setText("")
        self.log_line(f"已选择仓库：{r['full_name']}")

        owner, name = self.repo_parts()

        def load_branches_and_scan():
            branches = self.client.branches(owner, name) or [default_br]
            active_branch = default_br if default_br in branches else branches[0]
            report = detect_remote_repo(self.client, owner, name, active_branch)
            return branches, active_branch, report

        def done(res):
            if gen != self._selection_gen:
                return
            branches, active_branch, report = res
            self.branch_combo.blockSignals(True)
            self.branch_combo.clear()
            for b in branches:
                self.branch_combo.addItem(b, b)
            idx = self.branch_combo.findData(active_branch)
            if idx >= 0:
                self.branch_combo.setCurrentIndex(idx)
            self.branch_combo.blockSignals(False)
            self._apply_detection_report(report)
            self._load_repo_override()
            self.check_updates(force=True)

        self.run_task(load_branches_and_scan, done)

    def on_branch_changed(self) -> None:
        if not self.client or not self.selected:
            return
        self._selection_gen += 1
        self.last_sha = None
        self.latest_run = None
        self.scan_selected_repo()

    def scan_selected_repo(self) -> None:
        if not self.client or not self.selected:
            return
        gen = self._selection_gen
        owner, name = self.repo_parts()
        branch = self.active_branch()
        self.status.setText(f"状态：正在扫描 {branch} 分支项目结构...")
        self.run_task(
            lambda: detect_remote_repo(self.client, owner, name, branch),
            lambda rep: self._on_scan_done(gen, rep),
        )

    def _on_scan_done(self, gen: int, report: DetectionReport) -> None:
        if gen != self._selection_gen:
            return
        self._apply_detection_report(report)
        self.check_updates(force=True)

    def _apply_detection_report(self, report: DetectionReport) -> None:
        self.current_report = report
        p = report.primary
        self.wf_badge.setText(
            "工作流：已安装 ✓" if report.workflow_installed else "工作流：未安装"
        )
        self.wf_badge.setStyleSheet(
            "color:#4ade80;font-weight:600;" if report.workflow_installed else "color:#fbbf24;font-weight:600;"
        )

        self.cand_combo.blockSignals(True)
        self.cand_combo.clear()
        for c in report.candidates:
            self.cand_combo.addItem(f"[{c.working_dir}] {c.label}", c)
        if not report.candidates:
            self.cand_combo.addItem(f"[{p.working_dir}] {p.label}", p)
        self.cand_combo.blockSignals(False)

        self._render_project_details(p)

    def on_candidate_selected(self) -> None:
        cand = self.cand_combo.currentData()
        if cand is not None:
            self._render_project_details(cand)

    def _render_project_details(self, proj) -> None:
        lines = [
            f"<b>识别结果：</b>{proj.label} &nbsp;|&nbsp; <b>目录：</b><code>{proj.working_dir}</code> "
            f"&nbsp;|&nbsp; <b>包管理：</b>{proj.package_manager} &nbsp;|&nbsp; <b>JDK：</b>{proj.java_version}"
        ]
        if proj.notes:
            lines.append("• " + "；".join(proj.notes))
        if proj.warnings:
            lines.append("<span style='color:#fbbf24'>⚠ " + "；".join(proj.warnings) + "</span>")
        self.detect_summary.setText("<br>".join(lines))

        # Populate editable defaults
        idx_t = self.type_combo.findData(proj.project_type)
        self.type_combo.setCurrentIndex(idx_t if idx_t >= 0 else 0)
        self.workdir_edit.setText(proj.working_dir)
        idx_pm = self.pm_combo.findData(proj.package_manager)
        self.pm_combo.setCurrentIndex(idx_pm if idx_pm >= 0 else 0)
        idx_j = self.java_combo.findData(proj.java_version)
        self.java_combo.setCurrentIndex(idx_j if idx_j >= 0 else 0)

    def _load_repo_override(self) -> None:
        if not self.selected:
            return
        ov = self.config.get_repo_override(self.selected["full_name"])
        if not ov:
            return
        if ov.get("project_type"):
            idx = self.type_combo.findData(ov["project_type"])
            if idx >= 0:
                self.type_combo.setCurrentIndex(idx)
        if ov.get("working_dir"):
            self.workdir_edit.setText(ov["working_dir"])
        if ov.get("package_manager"):
            idx = self.pm_combo.findData(ov["package_manager"])
            if idx >= 0:
                self.pm_combo.setCurrentIndex(idx)
        if ov.get("java_version"):
            idx = self.java_combo.findData(ov["java_version"])
            if idx >= 0:
                self.java_combo.setCurrentIndex(idx)
        if ov.get("build_mode"):
            idx = self.mode_combo.findData(ov["build_mode"])
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)

    def _save_repo_override(self) -> Dict[str, str]:
        cfg = {
            "project_type": self.type_combo.currentData() or "auto",
            "working_dir": self.workdir_edit.text().strip() or ".",
            "package_manager": self.pm_combo.currentData() or "auto",
            "java_version": self.java_combo.currentData() or "auto",
            "build_mode": self.mode_combo.currentData() or "debug",
        }
        if self.selected:
            self.config.set_repo_override(self.selected["full_name"], cfg)
        return cfg

    def repo_parts(self):
        if not self.client or not self.selected:
            raise RuntimeError("请先连接 GitHub 并选择一个仓库。")
        return self.selected["owner"]["login"], self.selected["name"]

    def active_branch(self) -> str:
        val = self.branch_combo.currentData()
        if val:
            return str(val)
        return (self.selected or {}).get("default_branch") or "main"

    def open_repo_web(self) -> None:
        if self.selected and self.selected.get("html_url"):
            webbrowser.open(self.selected["html_url"])

    def open_latest_run_web(self) -> None:
        if self.latest_run and self.latest_run.get("html_url"):
            webbrowser.open(self.latest_run["html_url"])

    def open_signing_dialog(self) -> None:
        try:
            owner, repo = self.repo_parts()
        except Exception as exc:
            QMessageBox.warning(self, "提示", str(exc))
            return
        SigningDialog(self.client, owner, repo, self).exec()

    # ---------- Workflow Install & Cloud Build ----------

    def install_workflow(self) -> None:
        try:
            owner, repo = self.repo_parts()
        except Exception as exc:
            QMessageBox.warning(self, "尚未选择仓库", str(exc))
            return
        branch = self.active_branch()

        def check_and_put():
            existing_txt = self.client.read_text_file(owner, repo, WORKFLOW_PATH, branch)
            return existing_txt

        def after_check(existing_txt: Optional[str]):
            if existing_txt is not None:
                if existing_txt.strip() == WORKFLOW.strip():
                    QMessageBox.information(self, "已是最新", "仓库中的打包工作流已是最新版本，无需更新。")
                    return
                ans = QMessageBox.question(
                    self,
                    "确认更新工作流",
                    f"仓库 {owner}/{repo}（分支 {branch}）已存在 {WORKFLOW_PATH}，且内容与新版模板不同。\n"
                    "是否确认更新此工作流文件？（不会触碰仓库中的任何其他源码文件）",
                )
                if ans != QMessageBox.Yes:
                    return
            self.run_task(
                lambda: self.client.put_file(
                    owner,
                    repo,
                    WORKFLOW_PATH,
                    WORKFLOW,
                    branch,
                    "Install/Update APK Auto Builder workflow",
                ),
                lambda _: self._on_workflow_installed(),
            )

        self.run_task(check_and_put, after_check)

    def _on_workflow_installed(self) -> None:
        self.wf_badge.setText("工作流：已安装 ✓")
        self.wf_badge.setStyleSheet("color:#4ade80;font-weight:600;")
        if self.current_report:
            self.current_report.workflow_installed = True
        self.status.setText("状态：自动打包工作流已安装")
        self.log_line("已写入 .github/workflows/apk-build.yml。现在可以点击“立即云端打包”。")
        QMessageBox.information(
            self,
            "安装完成",
            "自动打包工作流已安全写入仓库。\n你可以点击“立即云端打包”，或向仓库提交新代码自动触发构建。",
        )

    def start_build(self) -> None:
        try:
            owner, repo = self.repo_parts()
        except Exception as exc:
            QMessageBox.warning(self, "尚未选择仓库", str(exc))
            return

        if self.current_report and not self.current_report.workflow_installed:
            ans = QMessageBox.question(
                self,
                "尚未安装工作流",
                "检测到该仓库尚未安装 APK 自动打包工作流。\n是否现在自动安装并提示后立即打包？",
            )
            if ans == QMessageBox.Yes:
                self.install_workflow()
            return

        if (
            self.current_report
            and not self.current_report.primary.supported
            and self.type_combo.currentData() == "auto"
        ):
            QMessageBox.warning(
                self,
                "项目兼容性提示",
                f"当前识别结果为：{self.current_report.primary.label}\n\n"
                + "\n".join(self.current_report.primary.warnings)
                + "\n\n如果项目实际在某个受支持的子目录中，请在下方手动修改“类型”和“目录”后再试。",
            )
            return

        cfg = self._save_repo_override()
        branch = self.active_branch()

        def task():
            if cfg["build_mode"] == "release":
                try:
                    secrets = self.client.list_repo_secrets(owner, repo)
                    if "ANDROID_KEYSTORE_BASE64" not in secrets:
                        raise RuntimeError(
                            "Release 构建需要先配置 ANDROID_KEYSTORE_BASE64 等签名 Secrets，请先点击“配置 Release 签名”。"
                        )
                except RuntimeError:
                    raise
                except Exception:
                    pass
            self.client.dispatch(owner, repo, branch, inputs=cfg)
            return True

        def done(_):
            self.status.setText("状态：已提交云端打包任务，正在等待 GitHub Runner 启动...")
            self.step_detail.setText(
                f"参数：类型={cfg['project_type']}，目录={cfg['working_dir']}，模式={cfg['build_mode']}，JDK={cfg['java_version']}"
            )
            self.log_line(
                f"已触发云端打包（分支：{branch}，模式：{cfg['build_mode']}，目录：{cfg['working_dir']}）。"
            )
            # Switch to fast polling immediately
            self.timer.setInterval(int(self.config.data.get("poll_active_sec", 10)) * 1000)
            QTimer.singleShot(3500, lambda: self.check_updates(force=True))

        self.run_task(task, done)

    # ---------- Polling & Job Steps ----------

    def check_updates(self, force: bool = False) -> None:
        if not self.client or not self.selected:
            return
        if self._poll_inflight and not force:
            return
        self._poll_inflight = True
        gen = self._selection_gen
        owner, repo = self.repo_parts()
        branch = self.active_branch()

        def task():
            sha = self.client.latest_commit(owner, repo, branch)
            runs_resp = self.client.workflow_runs(owner, repo, branch=branch)
            runs = runs_resp.get("workflow_runs", [])
            jobs: List[Dict[str, Any]] = []
            if runs:
                top = runs[0]
                if top.get("status") in ("queued", "in_progress") or top.get("conclusion") == "failure":
                    try:
                        jobs = self.client.run_jobs(owner, repo, top["id"])
                    except Exception:
                        jobs = []
            return sha, runs_resp, jobs

        def done(res):
            self._poll_inflight = False
            if gen != self._selection_gen:
                return
            sha, runs_resp, jobs = res
            if self.last_sha is not None and sha and sha != self.last_sha:
                self.log_line("检测到当前分支有新提交，GitHub Actions 将自动触发构建。")
            self.last_sha = sha

            if runs_resp.get("workflow_missing"):
                self.wf_badge.setText("工作流：未安装")
                self.wf_badge.setStyleSheet("color:#fbbf24;font-weight:600;")
                self.status.setText("状态：尚未安装打包工作流，请先点击“安装 / 更新构建工作流”")
                self.step_detail.setText("")
                return

            runs = runs_resp.get("workflow_runs", [])
            if not runs:
                self.status.setText("状态：工作流已就绪，尚无运行记录")
                self.step_detail.setText("点击“立即云端打包”或向仓库提交代码即可开始编译。")
                return

            run = runs[0]
            self.latest_run = run
            self.open_run_btn.setEnabled(True)
            status = run.get("status") or ""
            conclusion = run.get("conclusion") or ""
            run_no = run.get("run_number")
            run_id = int(run["id"])

            if status in ("queued", "in_progress"):
                self.timer.setInterval(int(self.config.data.get("poll_active_sec", 10)) * 1000)
                self.status.setText(f"状态：云端正在构建中（运行 #{run_no} - {status}）")
                self.step_detail.setText(self._format_active_steps(jobs))
            else:
                self.timer.setInterval(int(self.config.data.get("poll_idle_sec", 30)) * 1000)
                if conclusion == "success":
                    self.status.setText(f"状态：最近一次构建成功（运行 #{run_no}）")
                    self.step_detail.setText("构建成功！APK 产物已就绪。")
                    full_name = self.selected["full_name"]
                    if (
                        self.config.auto_download
                        and not self.config.is_run_downloaded(full_name, run_id)
                        and not self._download_inflight
                    ):
                        self.log_line(f"检测到构建 #{run_no} 成功，开始自动下载并校验 APK...")
                        self.download_apk(auto_run_id=run_id)
                elif conclusion == "failure":
                    self.status.setText(f"状态：构建失败（运行 #{run_no}）")
                    fail_info = self._format_failed_steps(jobs)
                    self.step_detail.setText(fail_info)
                    self.log_line(f"构建 #{run_no} 失败：{fail_info}")
                else:
                    self.status.setText(f"状态：构建 {conclusion or status}（运行 #{run_no}）")
                    self.step_detail.setText("")

        def err(msg: str):
            self._poll_inflight = False
            if gen == self._selection_gen:
                self.log_line("状态刷新失败：" + msg)

        self.run_task(task, done, err, show_busy=False)

    @staticmethod
    def _format_active_steps(jobs: List[Dict[str, Any]]) -> str:
        for job in jobs:
            steps = job.get("steps") or []
            running = [s for s in steps if s.get("status") == "in_progress"]
            done_cnt = sum(1 for s in steps if s.get("status") == "completed")
            if running:
                cur = running[-1]
                return f"正在执行步骤 [{done_cnt + 1}/{len(steps)}]：{cur.get('name')}"
            if steps:
                return f"已完成 {done_cnt}/{len(steps)} 个步骤..."
        return "正在排队等待 GitHub Runner 分配构建环境..."

    @staticmethod
    def _format_failed_steps(jobs: List[Dict[str, Any]]) -> str:
        failed = []
        for job in jobs:
            for s in job.get("steps") or []:
                if s.get("conclusion") == "failure":
                    failed.append(s.get("name", "未知步骤"))
        if failed:
            return "失败步骤：" + " -> ".join(failed) + "（可点击“查看云端日志”查看完整输出）"
        return "请点击“查看云端日志”查看详细报错原因。"

    # ---------- Download & Persistence ----------

    def download_apk(self, auto_run_id: Optional[int] = None) -> None:
        if not self.client or not self.selected:
            QMessageBox.warning(self, "提示", "请先连接并选择仓库。")
            return
        if self._download_inflight:
            return
        self._download_inflight = True
        owner, repo = self.repo_parts()
        full_name = self.selected["full_name"]
        branch = self.active_branch()

        def task():
            runs = self.client.workflow_runs(owner, repo, branch=branch).get("workflow_runs", [])
            if auto_run_id is not None:
                run = next((x for x in runs if int(x.get("id", 0)) == int(auto_run_id)), None)
            else:
                run = next(
                    (
                        x
                        for x in runs
                        if x.get("status") == "completed" and x.get("conclusion") == "success"
                    ),
                    None,
                )
            if not run or run.get("status") != "completed" or run.get("conclusion") != "success":
                raise RuntimeError("当前分支没有找到已成功完成的构建记录。")

            arts = self.client.artifacts(owner, repo, run["id"]).get("artifacts", [])
            art = next(
                (a for a in arts if a["name"] == "android-apk" and not a.get("expired")),
                None,
            )
            if not art:
                raise RuntimeError("成功的构建中没有找到 android-apk 产物（可能已过期）。")
            zip_bytes = self.client.download_artifact(owner, repo, art["id"])
            saved_list = extract_and_save_apks(
                zip_bytes,
                self.output_dir,
                repo,
                branch,
                int(run["run_number"]),
            )
            return int(run["id"]), int(run["run_number"]), saved_list

        def done(res):
            self._download_inflight = False
            run_id, run_no, saved_list = res
            self.config.mark_run_downloaded(full_name, run_id)
            for item in saved_list:
                self.config.add_download_record(
                    {
                        "repo": full_name,
                        "branch": branch,
                        "run_id": run_id,
                        "run_number": run_no,
                        "file_path": str(item.path),
                        "size_bytes": item.size_bytes,
                        "sha256": item.sha256,
                    }
                )
                self.log_line(
                    f"APK 校验通过并已保存：{item.path}（{format_size(item.size_bytes)}，SHA256: {item.sha256[:12]}...）"
                )
            self._refresh_history_list()
            self.status.setText(
                f"状态：APK 已{'自动' if auto_run_id else ''}下载并校验完成（{len(saved_list)} 个文件）"
            )
            paths_str = "\n".join(str(x.path) for x in saved_list)
            box = QMessageBox(self)
            box.setWindowTitle("APK 下载完成")
            box.setText(f"已通过完整性校验并保存 {len(saved_list)} 个 APK 文件：\n\n{paths_str}")
            open_btn = box.addButton("打开保存目录", QMessageBox.ActionRole)
            box.addButton("确定", QMessageBox.AcceptRole)
            box.exec()
            if box.clickedButton() == open_btn:
                open_directory(self.output_dir)

        def err(msg: str):
            self._download_inflight = False
            self.status.setText("状态：APK 下载或校验失败")
            self.log_line("下载失败：" + msg)
            if auto_run_id is None:
                QMessageBox.critical(self, "下载失败", msg)

        self.run_task(task, done, err)

    def _refresh_history_list(self) -> None:
        self.history_list.clear()
        for rec in self.config.get_download_history():
            p = rec.get("file_path", "")
            exists = "✓" if p and Path(p).is_file() else "文件已移动"
            sz = format_size(int(rec.get("size_bytes") or 0))
            txt = (
                f"[{rec.get('downloaded_at', '')}] {rec.get('repo')} #{rec.get('run_number')} "
                f"| {Path(p).name} ({sz}) [{exists}]"
            )
            item = QListWidgetItem(txt)
            item.setData(Qt.UserRole, p)
            self.history_list.addItem(item)

    def _open_history_item(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.UserRole)
        if p:
            open_directory(p)

    def _open_selected_history(self) -> None:
        item = self.history_list.currentItem()
        if item:
            self._open_history_item(item)
        else:
            open_directory(self.output_dir)

    def choose_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 APK 保存文件夹", self.output_dir)
        if folder:
            self.output_dir = folder
            self.config.output_dir = folder
            self._update_output_label()


def main() -> None:
    import sys

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
