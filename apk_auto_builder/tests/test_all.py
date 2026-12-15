import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.apk_utils import ApkValidationError, extract_and_save_apks, validate_apk_bytes
from app.config import AppConfig, mask_secrets
from app.detector import (
    collect_uploadable_files,
    detect_local_dir,
    detect_remote_repo,
    sanitize_java_package_id,
)
from app.github_api import GitHubClient, GitHubError
from app.workflow import WORKFLOW, WORKFLOW_PATH


def make_valid_apk_bytes(manifest_xml: bytes = b"<manifest/>", dex: bytes | None = None) -> bytes:
    if dex is None:
        dex = b"dex\n035\x00" + bytes((i * 37) % 251 for i in range(2048))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AndroidManifest.xml", manifest_xml)
        zf.writestr("classes.dex", dex)
        zf.writestr("resources.arsc", b"ARSC" + b"\x00" * 128)
    return buf.getvalue()


def make_artifact_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


class TestConfigAndSecurity(unittest.TestCase):
    def test_mask_secrets(self):
        msg = "Authorization failed for ghp_1234567890abcdef and github_pat_ABCDEFGHIJ123456 and Bearer tok123456789"
        masked = mask_secrets(msg)
        self.assertNotIn("ghp_1234567890abcdef", masked)
        self.assertNotIn("github_pat_ABCDEFGHIJ123456", masked)
        self.assertNotIn("tok123456789", masked)

    def test_config_persistence_and_no_secret_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"token": "secret", "output_dir": tmp}), encoding="utf-8")
            cfg = AppConfig(cfg_path)
            self.assertNotIn("token", cfg.data)
            cfg.mark_run_downloaded("alice/demo", 101)
            cfg.add_download_record({"repo": "alice/demo", "run_id": 101, "run_number": 5, "file_path": "/tmp/a.apk", "size_bytes": 2048})
            cfg2 = AppConfig(cfg_path)
            self.assertTrue(cfg2.is_run_downloaded("alice/demo", 101))
            self.assertEqual(len(cfg2.get_download_history("alice/demo")), 1)


class TestProjectDetection(unittest.TestCase):
    def test_sanitize_package_id(self):
        pkg = sanitize_java_package_id("My-Cool_App 2026!")
        self.assertRegex(pkg, r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
        self.assertNotIn("-", pkg)

    def test_native_android_java21_and_subdir_java11(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "settings.gradle.kts").write_text("", encoding="utf-8")
            (root / "app").mkdir()
            (root / "app" / "build.gradle.kts").write_text("android { compileOptions { sourceCompatibility = JavaVersion.VERSION_21 } }", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "native_android")
            self.assertEqual(rep.primary.java_version, "21")
            self.assertTrue(rep.primary.has_gradlew)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "mobile"
            (sub / "app" / "src" / "main").mkdir(parents=True)
            (sub / "gradle" / "wrapper").mkdir(parents=True)
            (sub / "build.gradle").write_text("", encoding="utf-8")
            (sub / "app" / "build.gradle").write_text("", encoding="utf-8")
            (sub / "app" / "src" / "main" / "AndroidManifest.xml").write_text("<manifest/>", encoding="utf-8")
            (sub / "gradle" / "wrapper" / "gradle-wrapper.properties").write_text("distributionUrl=https\\://services.gradle.org/distributions/gradle-6.7.1-all.zip", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "native_android")
            self.assertEqual(rep.primary.working_dir, "mobile")
            self.assertEqual(rep.primary.java_version, "11")
            self.assertFalse(rep.primary.has_gradlew)

    def test_flutter_expo_rn_web_static_and_unsupported(self):
        # Flutter without android/
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pubspec.yaml").write_text("name: my_flutter_app\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "flutter")
            self.assertFalse(rep.primary.has_android_dir)

        # Expo in subdir with pnpm
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "apps" / "mobile"
            sub.mkdir(parents=True)
            (sub / "package.json").write_text(json.dumps({"name": "expo-app", "dependencies": {"expo": "^51.0.0"}}), encoding="utf-8")
            (sub / "pnpm-lock.yaml").write_text("", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "expo")
            self.assertEqual(rep.primary.working_dir, "apps/mobile")
            self.assertEqual(rep.primary.package_manager, "pnpm")

        # Web project with yarn
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(json.dumps({"name": "vite-web", "scripts": {"build": "vite build"}}), encoding="utf-8")
            (root / "yarn.lock").write_text("", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "web_package")
            self.assertEqual(rep.primary.package_manager, "yarn")

        # Pure static HTML
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<html><body>Hello</body></html>", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "static_html")

        # React Native with android/
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "android").mkdir()
            (root / "android" / "build.gradle").write_text("", encoding="utf-8")
            (root / "package.json").write_text(json.dumps({"name": "rn-app", "dependencies": {"react-native": "0.74.0"}}), encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "react_native")
            self.assertTrue(rep.primary.has_android_dir)

        # Capacitor & Cordova
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(json.dumps({"name": "cap-app", "dependencies": {"@capacitor/core": "^6.0.0"}}), encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "capacitor")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.xml").write_text("<widget/>", encoding="utf-8")
            (root / "package.json").write_text(json.dumps({"name": "cord-app", "dependencies": {"cordova": "^12.0.0"}}), encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "cordova")

        # Unity & Godot unsupported
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ProjectSettings").mkdir()
            (root / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.10f1", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "unsupported_unity")
            self.assertFalse(rep.primary.supported)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "project.godot").write_text("[application]", encoding="utf-8")
            rep = detect_local_dir(root)
            self.assertEqual(rep.primary.project_type, "unsupported_godot")
            self.assertFalse(rep.primary.supported)

    def test_collect_uploadable_files_skips_secrets_and_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
            (root / ".env").write_text("SECRET=123", encoding="utf-8")
            (root / "release.jks").write_bytes(b"ks")
            (root / "node_modules" / "pkg").mkdir(parents=True)
            (root / "node_modules" / "pkg" / "index.js").write_text("", encoding="utf-8")
            files, skipped = collect_uploadable_files(root)
            self.assertEqual(files, ["index.html"])
            self.assertIn(".env", skipped)
            self.assertIn("release.jks", skipped)


class TestApkUtils(unittest.TestCase):
    def test_extract_and_validate_multi_apks(self):
        apk1 = make_valid_apk_bytes()
        apk2 = make_valid_apk_bytes(dex=b"dex\n035\x00" + bytes((i * 19) % 251 for i in range(2400)))
        zbytes = make_artifact_zip({"arm64/app-arm64.apk": apk1, "app-universal.apk": apk2})
        with tempfile.TemporaryDirectory() as tmp:
            saved = extract_and_save_apks(zbytes, tmp, "demo-app", "main", 7)
            self.assertEqual(len(saved), 2)
            for s in saved:
                self.assertTrue(s.path.is_file())
                self.assertEqual(len(s.sha256), 64)
            # Duplicate save creates unique filename instead of overwriting
            saved_again = extract_and_save_apks(zbytes, tmp, "demo-app", "main", 7)
            self.assertNotEqual(saved[0].path, saved_again[0].path)

    def test_invalid_apk_rejected(self):
        bad_buf = io.BytesIO()
        with zipfile.ZipFile(bad_buf, "w") as zf:
            zf.writestr("hello.txt", b"not an apk" * 200)
        with self.assertRaises(ApkValidationError):
            validate_apk_bytes(bad_buf.getvalue(), "fake.apk")


class TestWorkflowDetectionScript(unittest.TestCase):
    def test_all_bash_blocks_valid_syntax(self):
        blocks = re.findall(r"        run: \|\n((?:          .*\n|\n)+)", WORKFLOW)
        self.assertGreaterEqual(len(blocks), 5)
        for idx, blk in enumerate(blocks):
            dedented = "\n".join(line[10:] if len(line) >= 10 else "" for line in blk.splitlines())
            proc = subprocess.run(["bash", "-n"], input=dedented, text=True, capture_output=True)
            self.assertEqual(proc.returncode, 0, f"Bash block #{idx} syntax error: {proc.stderr}")

    def test_embedded_ci_detector_script(self):
        # Extract python3 - <<'PY' ... PY block from WORKFLOW and run it in temp repos
        m = re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY", WORKFLOW, re.DOTALL)
        self.assertIsNotNone(m)
        raw_lines = m.group(1).splitlines()
        min_indent = min(len(line) - len(line.lstrip()) for line in raw_lines if line.strip())
        script = "\n".join(line[min_indent:] if len(line) >= min_indent else "" for line in raw_lines)

        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "my_sub_flutter"
            (repo_dir / "mobile").mkdir(parents=True)
            (repo_dir / "mobile" / "pubspec.yaml").write_text("name: cool_app\ndependencies:\n  flutter:\n    sdk: flutter\n", encoding="utf-8")
            gh_out = Path(tmp) / "github_output.txt"
            gh_out.write_text("", encoding="utf-8")
            env = {
                **os.environ,
                "GITHUB_OUTPUT": str(gh_out),
                "INPUT_TYPE": "auto",
                "INPUT_DIR": ".",
                "INPUT_MODE": "debug",
                "INPUT_PM": "auto",
                "INPUT_JAVA": "auto",
                "REPO_NAME": "my-repo",
            }
            proc = subprocess.run([sys.executable, "-c", script], cwd=str(repo_dir), env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            out_txt = gh_out.read_text(encoding="utf-8")
            self.assertIn("kind=flutter", out_txt)
            self.assertIn("workdir=mobile", out_txt)


class TestGitHubIntegrationOverHttp(unittest.TestCase):
    def test_end_to_end_http_flow(self):
        apk_bytes = make_valid_apk_bytes()
        artifact_zip = make_artifact_zip({"app-debug.apk": apk_bytes})
        state = {
            "device_polls": 0,
            "files": {
                "package.json": json.dumps({"name": "web-demo", "scripts": {"build": "vite build"}}),
                "pnpm-lock.yaml": "",
            },
            "dispatched": None,
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code, obj, headers=None):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if headers:
                    for k, v in headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                path = urlparse(self.path).path
                if path == "/login/device/code":
                    self._send_json(200, {"device_code": "dev123", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device", "interval": 1, "expires_in": 30})
                elif path == "/login/oauth/access_token":
                    state["device_polls"] += 1
                    if state["device_polls"] == 1:
                        self._send_json(200, {"error": "authorization_pending"})
                    else:
                        self._send_json(200, {"access_token": "gho_real_mock_token_123456"})
                elif path == "/repos/alice/web-demo/actions/workflows/apk-build.yml/dispatches":
                    state["dispatched"] = json.loads(raw)
                    self.send_response(204)
                    self.end_headers()
                else:
                    self._send_json(404, {"message": "Not Found"})

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                path = urlparse(self.path).path
                prefix = "/repos/alice/web-demo/contents/"
                if path.startswith(prefix):
                    rel = path[len(prefix):]
                    state["files"][rel] = base64.b64decode(payload["content"]).decode("utf-8")
                    self._send_json(201, {"content": {"path": rel, "sha": "sha_wf"}})
                else:
                    self._send_json(404, {"message": "Not Found"})

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/user":
                    self._send_json(200, {"login": "alice"}, {"X-OAuth-Scopes": "repo, workflow"})
                elif path == "/user/repos":
                    self._send_json(200, [{"name": "web-demo", "full_name": "alice/web-demo", "private": False, "default_branch": "main", "owner": {"login": "alice"}}])
                elif path == "/repos/alice/web-demo/branches":
                    self._send_json(200, [{"name": "main"}, {"name": "dev"}])
                elif path == "/repos/alice/web-demo/git/trees/main":
                    tree = [{"path": k, "type": "blob"} for k in state["files"]]
                    self._send_json(200, {"tree": tree, "truncated": False})
                elif path.startswith("/repos/alice/web-demo/contents/"):
                    rel = path[len("/repos/alice/web-demo/contents/"):]
                    if rel in state["files"]:
                        b64 = base64.b64encode(state["files"][rel].encode("utf-8")).decode("ascii")
                        self._send_json(200, {"type": "file", "size": len(state["files"][rel]), "sha": "sha1", "content": b64})
                    else:
                        self._send_json(404, {"message": "Not Found"})
                elif path == "/repos/alice/web-demo/actions/workflows/apk-build.yml/runs":
                    if WORKFLOW_PATH not in state["files"]:
                        self._send_json(404, {"message": "Not Found"})
                    else:
                        self._send_json(200, {"workflow_runs": [{"id": 999, "run_number": 12, "status": "completed", "conclusion": "success"}]})
                elif path == "/repos/alice/web-demo/actions/runs/999/artifacts":
                    self._send_json(200, {"artifacts": [{"id": 555, "name": "android-apk", "expired": False}]})
                elif path == "/repos/alice/web-demo/actions/artifacts/555/zip":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.end_headers()
                    self.wfile.write(artifact_zip)
                else:
                    self._send_json(404, {"message": "Not Found"})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            # 1. OAuth Device Flow
            dc = GitHubClient.request_device_code("client_123", oauth_base=base)
            self.assertEqual(dc["user_code"], "ABCD-1234")
            tok = GitHubClient.poll_device_token("client_123", dc["device_code"], interval=1, timeout_sec=10, oauth_base=base)
            self.assertEqual(tok, "gho_real_mock_token_123456")

            # 2. Auth, Repo, Remote Detection
            client = GitHubClient(tok, api_base=base, oauth_base=base)
            auth_info = client.inspect_auth()
            self.assertEqual(auth_info["user"]["login"], "alice")
            self.assertEqual(client.branches("alice", "web-demo"), ["main", "dev"])

            rep = detect_remote_repo(client, "alice", "web-demo", "main")
            self.assertEqual(rep.primary.project_type, "web_package")
            self.assertEqual(rep.primary.package_manager, "pnpm")
            self.assertFalse(rep.workflow_installed)

            # Missing workflow returns graceful flag instead of raising
            missing_runs = client.workflow_runs("alice", "web-demo")
            self.assertTrue(missing_runs.get("workflow_missing"))

            # 3. Install workflow, dispatch, download, and validate APK
            client.put_file("alice", "web-demo", WORKFLOW_PATH, WORKFLOW, "main", "Install workflow")
            rep2 = detect_remote_repo(client, "alice", "web-demo", "main")
            self.assertTrue(rep2.workflow_installed)

            client.dispatch("alice", "web-demo", "main", inputs={"project_type": "web_package", "build_mode": "debug"})
            self.assertEqual(state["dispatched"]["inputs"]["project_type"], "web_package")

            runs = client.workflow_runs("alice", "web-demo")["workflow_runs"]
            art_id = client.artifacts("alice", "web-demo", runs[0]["id"])["artifacts"][0]["id"]
            zip_data = client.download_artifact("alice", "web-demo", art_id)

            with tempfile.TemporaryDirectory() as out_dir:
                saved = extract_and_save_apks(zip_data, out_dir, "web-demo", "main", runs[0]["run_number"])
                self.assertEqual(len(saved), 1)
                self.assertTrue(saved[0].path.is_file())
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
