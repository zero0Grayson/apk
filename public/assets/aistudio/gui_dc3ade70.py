import sys, os, zipfile, io, json
from pathlib import Path
from datetime import datetime
import keyring
from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QListWidget, QListWidgetItem, QTextEdit,
    QMessageBox, QComboBox, QProgressBar, QFileDialog, QGroupBox
)
from .github_api import GitHubClient, GitHubError
from .workflow import WORKFLOW, WORKFLOW_PATH

SERVICE = "APK-Auto-Builder"

class Worker(QThread):
    done = Signal(object)
    failed = Signal(str)
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
    def run(self):
        try:
            self.done.emit(self.fn())
        except Exception as e:
            self.failed.emit(str(e))

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("APK 自动工坊")
        self.resize(1040, 700)
        self.client = None
        self.repos = []
        self.selected = None
        self.last_sha = None
        self.last_downloaded_run = None
        self.busy = False
        self.output_dir = str(Path.home() / "Downloads" / "APK自动工坊")
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)

        self.setStyleSheet("""
            QMainWindow, QWidget { background:#171a21; color:#e8eaf0; font-size:14px; }
            QGroupBox { border:1px solid #343a46; border-radius:9px; margin-top:10px; padding:12px; }
            QGroupBox::title { subcontrol-origin: margin; left:12px; padding:0 5px; color:#9ba7bd; }
            QLineEdit, QListWidget, QTextEdit, QComboBox {
                background:#202530; border:1px solid #394252; border-radius:6px; padding:8px; color:#f0f2f6;
            }
            QPushButton { background:#303949; border:0; border-radius:7px; padding:10px 16px; color:white; }
            QPushButton:hover { background:#40516b; }
            QPushButton:disabled { background:#292e38; color:#727b89; }
            QPushButton#primary { background:#2563eb; font-weight:600; }
            QPushButton#primary:hover { background:#1d4ed8; }
            QLabel#muted { color:#9ba7bd; }
        """)

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        header = QHBoxLayout()
        title = QLabel("APK 自动工坊")
        title.setStyleSheet("font-size:25px;font-weight:700;")
        header.addWidget(title)
        header.addStretch()
        self.user_label = QLabel("未连接 GitHub")
        self.user_label.setObjectName("muted")
        header.addWidget(self.user_label)
        outer.addLayout(header)

        auth = QGroupBox("GitHub 连接")
        auth_l = QHBoxLayout(auth)
        self.token = QLineEdit()
        self.token.setPlaceholderText("粘贴 GitHub Fine-grained Personal Access Token")
        self.token.setEchoMode(QLineEdit.Password)
        self.connect_btn = QPushButton("连接 GitHub")
        self.connect_btn.setObjectName("primary")
        self.connect_btn.clicked.connect(self.connect_github)
        auth_l.addWidget(self.token, 1)
        auth_l.addWidget(self.connect_btn)
        outer.addWidget(auth)

        body = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(QLabel("可访问的仓库"))
        self.repo_list = QListWidget()
        self.repo_list.currentRowChanged.connect(self.select_repo)
        left.addWidget(self.repo_list, 1)
        self.refresh_btn = QPushButton("刷新仓库列表")
        self.refresh_btn.clicked.connect(self.load_repos)
        left.addWidget(self.refresh_btn)
        body.addLayout(left, 1)

        right = QVBoxLayout()
        self.repo_title = QLabel("请选择一个仓库")
        self.repo_title.setStyleSheet("font-size:19px;font-weight:600;")
        right.addWidget(self.repo_title)
        self.repo_info = QLabel("连接 GitHub 后选择需要打包的项目。")
        self.repo_info.setObjectName("muted")
        self.repo_info.setWordWrap(True)
        right.addWidget(self.repo_info)

        actions = QHBoxLayout()
        self.install_btn = QPushButton("安装 / 更新自动打包工作流")
        self.install_btn.clicked.connect(self.install_workflow)
        self.build_btn = QPushButton("立即打包")
        self.build_btn.setObjectName("primary")
        self.build_btn.clicked.connect(self.start_build)
        self.download_btn = QPushButton("下载最新 APK")
        self.download_btn.clicked.connect(self.download_apk)
        actions.addWidget(self.install_btn)
        actions.addWidget(self.build_btn)
        actions.addWidget(self.download_btn)
        right.addLayout(actions)

        self.status = QLabel("状态：等待连接")
        self.status.setStyleSheet("font-size:16px;font-weight:600;")
        right.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        right.addWidget(self.progress)

        log_label = QLabel("构建日志 / 操作记录")
        right.addWidget(log_label)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        right.addWidget(self.log, 1)

        outrow = QHBoxLayout()
        self.out_label = QLabel(f"APK 保存位置：{self.output_dir}")
        self.out_label.setObjectName("muted")
        choose = QPushButton("更改")
        choose.clicked.connect(self.choose_output)
        outrow.addWidget(self.out_label, 1)
        outrow.addWidget(choose)
        right.addLayout(outrow)
        body.addLayout(right, 2)
        outer.addLayout(body, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_updates)
        self.timer.start(60000)

        saved = keyring.get_password(SERVICE, "github_token")
        if saved:
            self.token.setText(saved)
            self.log_line("已从 Windows 凭据存储读取此前保存的 GitHub Token。")

    def log_line(self, text):
        self.log.append(f"[{datetime.now().strftime('%H:%M:%S')}] {text}")

    def run_worker(self, fn, success):
        if self.busy:
            return
        self.busy = True
        self.progress.show()
        self.worker = Worker(fn)
        self.worker.done.connect(lambda result: self._worker_done(result, success))
        self.worker.failed.connect(self._worker_failed)
        self.worker.start()

    def _worker_done(self, result, success):
        self.busy = False
        self.progress.hide()
        success(result)

    def _worker_failed(self, error):
        self.busy = False
        self.progress.hide()
        self.status.setText("状态：操作失败")
        self.log_line("错误：" + error)
        QMessageBox.critical(self, "操作失败", error)

    def connect_github(self):
        token = self.token.text().strip()
        if not token:
            QMessageBox.warning(self, "需要 Token", "请先粘贴 GitHub Token。")
            return
        def task():
            c = GitHubClient(token)
            u = c.user()
            return c, u
        def done(result):
            self.client, user = result
            keyring.set_password(SERVICE, "github_token", token)
            self.user_label.setText(f"已连接：{user.get('login')}")
            self.status.setText("状态：GitHub 已连接")
            self.log_line(f"GitHub 连接成功：{user.get('login')}")
            self.load_repos()
        self.run_worker(task, done)

    def load_repos(self):
        if not self.client:
            return
        self.run_worker(self.client.repos, self.show_repos)

    def show_repos(self, repos):
        self.repos = repos
        self.repo_list.clear()
        for r in repos:
            item = QListWidgetItem(f"{r['full_name']}  {'🔒' if r['private'] else '🌐'}")
            item.setData(Qt.UserRole, r)
            self.repo_list.addItem(item)
        self.log_line(f"已载入 {len(repos)} 个仓库。")

    def select_repo(self, row):
        if row < 0 or row >= self.repo_list.count():
            return
        self.selected = self.repo_list.item(row).data(Qt.UserRole)
        r = self.selected
        self.repo_title.setText(r["full_name"])
        self.repo_info.setText(
            f"默认分支：{r.get('default_branch') or '未知'}\n"
            f"可见性：{'私有' if r['private'] else '公开'}\n"
            f"最近更新：{r.get('updated_at','未知')}\n"
            "支持根目录 Android Gradle 项目，以及可构建为静态网页的常见 Web 项目。"
        )
        self.status.setText("状态：已选择仓库")
        self.log_line("已选择仓库：" + r["full_name"])

    def repo_parts(self):
        if not self.client or not self.selected:
            raise RuntimeError("请先连接 GitHub 并选择一个仓库。")
        return self.selected["owner"]["login"], self.selected["name"]

    def install_workflow(self):
        try:
            owner, repo = self.repo_parts()
        except Exception as e:
            QMessageBox.warning(self, "尚未选择仓库", str(e)); return
        branch = self.selected["default_branch"]
        def task():
            return self.client.put_file(owner, repo, WORKFLOW_PATH, WORKFLOW, branch,
                                        "Add APK Auto Builder workflow")
        def done(_):
            self.status.setText("状态：自动打包工作流已安装")
            self.log_line("已写入 GitHub Actions 工作流。后续向默认分支提交代码时会自动构建。")
            QMessageBox.information(self, "安装完成",
                "自动打包工作流已写入仓库。\nGitHub Actions 会在默认分支有新提交时启动构建。")
        self.run_worker(task, done)

    def start_build(self):
        try:
            owner, repo = self.repo_parts()
        except Exception as e:
            QMessageBox.warning(self, "尚未选择仓库", str(e)); return
        branch = self.selected["default_branch"]
        def task():
            self.client.dispatch(owner, repo, branch)
            return True
        def done(_):
            self.status.setText("状态：已提交云端打包任务")
            self.log_line("已请求 GitHub Actions 立即打包。")
        self.run_worker(task, done)

    def check_updates(self):
        if not self.client or not self.selected or self.busy:
            return
        owner, repo = self.repo_parts()
        branch = self.selected["default_branch"]
        def task():
            sha = self.client.latest_commit(owner, repo, branch)
            runs = self.client.workflow_runs(owner, repo).get("workflow_runs", [])
            return sha, runs
        def done(result):
            sha, runs = result
            if self.last_sha is not None and sha != self.last_sha:
                self.log_line("检测到仓库新提交，GitHub Actions 将自动构建。")
            self.last_sha = sha
            if runs:
                run = runs[0]
                conclusion = run.get("conclusion") or run.get("status")
                self.status.setText(f"状态：最近构建 {conclusion}（运行 #{run['run_number']}）")
                self.latest_run = run
                if (run.get("status") == "completed" and run.get("conclusion") == "success"
                        and self.last_downloaded_run != run["id"]):
                    self.log_line("检测到成功构建，准备自动下载 APK。")
                    self.download_apk(auto_run_id=run["id"])
            else:
                self.status.setText("状态：尚无构建记录，请先安装工作流")
        self.run_worker(task, done)

    def download_apk(self, auto_run_id=None):
        if not self.client or not self.selected:
            QMessageBox.warning(self, "提示", "请先连接并选择仓库。"); return
        owner, repo = self.repo_parts()
        def task():
            runs = self.client.workflow_runs(owner, repo).get("workflow_runs", [])
            run = next((x for x in runs if x.get("id") == auto_run_id), None) if auto_run_id else next(
                (x for x in runs if x.get("status") == "completed" and x.get("conclusion") == "success"), None)
            if not run or run.get("status") != "completed" or run.get("conclusion") != "success":
                raise RuntimeError("没有找到成功的构建记录。请先安装工作流并完成一次构建。")
            arts = self.client.artifacts(owner, repo, run["id"]).get("artifacts", [])
            art = next((a for a in arts if a["name"] == "android-apk" and not a.get("expired")), None)
            if not art:
                raise RuntimeError("成功的构建中没有找到 APK artifact。")
            data = self.client.download_artifact(owner, repo, art["id"])
            return data, run["run_number"]
        def done(result):
            data, run_no = result
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                candidates = [n for n in z.namelist() if n.lower().endswith(".apk")]
                if not candidates:
                    raise RuntimeError("下载的构建产物中没有 APK。")
                target = Path(self.output_dir) / f"{self.selected['name']}-build-{run_no}.apk"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(candidates[0]))
            self.last_downloaded_run = self.latest_run["id"] if getattr(self, "latest_run", None) else None
            self.status.setText("状态：APK 已自动下载" if auto_run_id else "状态：APK 已下载")
            self.log_line(f"APK 已保存：{target}")
            QMessageBox.information(self, "下载完成", f"APK 已保存到：\n{target}")
        self.run_worker(task, done)

    def choose_output(self):
        folder = QFileDialog.getExistingDirectory(self, "选择 APK 保存文件夹", self.output_dir)
        if folder:
            self.output_dir = folder
            self.out_label.setText(f"APK 保存位置：{folder}")

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
