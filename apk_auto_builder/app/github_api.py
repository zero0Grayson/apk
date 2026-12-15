import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from .config import mask_secrets

try:
    import requests as _requests
except ImportError:  # pragma: no cover - fallback for minimal test environments
    _requests = None

API = "https://api.github.com"
OAUTH_BASE = "https://github.com"


class GitHubError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(mask_secrets(message))
        self.status_code = status_code


class _SimpleResponse:
    def __init__(self, status_code: int, headers: Dict[str, str], content: bytes):
        self.status_code = status_code
        self.headers = headers
        self.content = content

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


class _UrllibSession:
    """Minimal fallback HTTP session when `requests` is absent in test containers."""

    def __init__(self):
        self.headers: Dict[str, str] = {}

    def request(
        self,
        method: str,
        url: str,
        timeout: int = 30,
        params: Optional[Dict[str, Any]] = None,
        json_data: Any = None,
        headers: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ) -> _SimpleResponse:
        if "json" in kwargs and json_data is None:
            json_data = kwargs["json"]
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{query}"
        req_headers = dict(self.headers)
        if headers:
            req_headers.update(headers)
        body = None
        if json_data is not None:
            body = json.dumps(json_data).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif "data" in kwargs and kwargs["data"] is not None:
            raw = kwargs["data"]
            if isinstance(raw, dict):
                body = urllib.parse.urlencode(raw).encode("utf-8")
                req_headers.setdefault(
                    "Content-Type", "application/x-www-form-urlencoded"
                )
            elif isinstance(raw, str):
                body = raw.encode("utf-8")
            else:
                body = raw
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return _SimpleResponse(
                    resp.status, dict(resp.headers.items()), resp.read()
                )
        except urllib.error.HTTPError as err:
            return _SimpleResponse(err.code, dict(err.headers.items()), err.read())
        except urllib.error.URLError as err:
            raise GitHubError(f"网络连接失败：{err.reason}") from err

    def get(self, url: str, timeout: int = 30, **kwargs: Any) -> _SimpleResponse:
        return self.request("GET", url, timeout=timeout, **kwargs)


class GitHubClient:
    def __init__(
        self,
        token: str,
        api_base: str = API,
        oauth_base: str = OAUTH_BASE,
    ):
        self.token = token.strip()
        self.api_base = api_base.rstrip("/")
        self.oauth_base = oauth_base.rstrip("/")
        self.s = _requests.Session() if _requests is not None else _UrllibSession()
        self.s.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "APK-Auto-Builder",
            }
        )
        self.last_scopes: str = ""

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = path if path.startswith("http") else self.api_base + path
        try:
            r = self.s.request(method, url, timeout=kwargs.pop("timeout", 30), **kwargs)
        except GitHubError:
            raise
        except Exception as exc:
            raise GitHubError(f"请求 GitHub 失败：{exc}") from exc

        scopes = r.headers.get("X-OAuth-Scopes") or r.headers.get("x-oauth-scopes")
        if scopes is not None:
            self.last_scopes = scopes

        if not r.ok:
            try:
                payload = r.json()
                detail = payload.get("message", r.text)
            except Exception:
                detail = r.text
            hint = ""
            if r.status_code == 401:
                hint = "（Token 无效或已过期，请重新授权）"
            elif r.status_code == 403:
                hint = "（权限不足或触发速率限制，请检查 Token 权限：Contents/Actions/Workflows Read and write）"
            elif r.status_code == 404:
                hint = "（目标资源不存在或 Token 未授权访问该仓库）"
            raise GitHubError(
                f"GitHub 返回 {r.status_code}: {detail}{hint}", status_code=r.status_code
            )
        if r.status_code == 204 or not r.content:
            return None
        return r.json()

    # ---------- Authentication & OAuth Device Flow ----------

    @staticmethod
    def request_device_code(
        client_id: str,
        scope: str = "repo workflow",
        oauth_base: str = OAUTH_BASE,
    ) -> Dict[str, Any]:
        cid = client_id.strip()
        if not cid:
            raise GitHubError("请先填写 GitHub OAuth App Client ID。")
        sess = _requests.Session() if _requests is not None else _UrllibSession()
        r = sess.request(
            "POST",
            f"{oauth_base.rstrip('/')}/login/device/code",
            headers={"Accept": "application/json", "User-Agent": "APK-Auto-Builder"},
            data={"client_id": cid, "scope": scope},
            timeout=20,
        )
        if not r.ok:
            raise GitHubError(f"申请 GitHub 授权码失败（HTTP {r.status_code}）：{r.text}", r.status_code)
        data = r.json()
        if "error" in data:
            raise GitHubError(
                f"GitHub OAuth 返回错误：{data.get('error_description') or data['error']}"
            )
        return data

    @staticmethod
    def poll_device_token(
        client_id: str,
        device_code: str,
        interval: int = 5,
        timeout_sec: int = 300,
        oauth_base: str = OAUTH_BASE,
        stop_check: Optional[Callable[[], bool]] = None,
    ) -> str:
        cid = client_id.strip()
        sess = _requests.Session() if _requests is not None else _UrllibSession()
        deadline = time.monotonic() + timeout_sec
        wait_sec = max(1, int(interval))
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                raise GitHubError("已取消 GitHub 浏览器授权。")
            time.sleep(wait_sec)
            if stop_check and stop_check():
                raise GitHubError("已取消 GitHub 浏览器授权。")
            r = sess.request(
                "POST",
                f"{oauth_base.rstrip('/')}/login/oauth/access_token",
                headers={"Accept": "application/json", "User-Agent": "APK-Auto-Builder"},
                data={
                    "client_id": cid,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                timeout=20,
            )
            if not r.ok:
                raise GitHubError(f"轮询授权结果失败（HTTP {r.status_code}）", r.status_code)
            data = r.json()
            if data.get("access_token"):
                return str(data["access_token"])
            err = data.get("error", "")
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                wait_sec += 5
                continue
            if err == "expired_token":
                raise GitHubError("授权码已过期，请重新发起浏览器授权。")
            if err == "access_denied":
                raise GitHubError("你已取消或拒绝 GitHub 授权。")
            raise GitHubError(
                f"GitHub 授权失败：{data.get('error_description') or err or '未知错误'}"
            )
        raise GitHubError("等待浏览器授权超时，请重试。")

    def user(self) -> Dict[str, Any]:
        return self.request("GET", "/user")

    def inspect_auth(self) -> Dict[str, Any]:
        u = self.user()
        return {
            "user": u,
            "scopes": self.last_scopes,
        }

    # ---------- Repositories & Branches ----------

    def repos(self, max_pages: int = 5) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            data = self.request(
                "GET",
                "/user/repos",
                params={
                    "per_page": 100,
                    "page": page,
                    "sort": "updated",
                    "affiliation": "owner,collaborator,organization_member",
                },
            )
            items.extend(data)
            if len(data) < 100:
                break
            page += 1
        return items

    def repo(self, owner: str, repo: str) -> Dict[str, Any]:
        return self.request("GET", f"/repos/{quote(owner)}/{quote(repo)}")

    def default_branch(self, owner: str, repo: str) -> str:
        return self.repo(owner, repo)["default_branch"]

    def branches(self, owner: str, repo: str) -> List[str]:
        data = self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/branches",
            params={"per_page": 100},
        )
        return [b["name"] for b in data]

    def create_repo(
        self, name: str, private: bool = True, description: str = ""
    ) -> Dict[str, Any]:
        return self.request(
            "POST",
            "/user/repos",
            json={
                "name": name.strip(),
                "private": bool(private),
                "description": description.strip(),
                "auto_init": False,
            },
        )

    def latest_commit(self, owner: str, repo: str, branch: str) -> Optional[str]:
        try:
            data = self.request(
                "GET",
                f"/repos/{quote(owner)}/{quote(repo)}/commits/{quote(branch, safe='')}",
            )
            return data["sha"]
        except GitHubError as exc:
            if exc.status_code in (404, 409):
                return None
            raise

    # ---------- Repository Tree & Files ----------

    def tree(self, owner: str, repo: str, branch: str) -> Tuple[List[Dict[str, Any]], bool]:
        """Returns (tree_items, truncated). Returns ([], False) on empty repo."""
        try:
            data = self.request(
                "GET",
                f"/repos/{quote(owner)}/{quote(repo)}/git/trees/{quote(branch, safe='')}",
                params={"recursive": "1"},
            )
            return data.get("tree", []), bool(data.get("truncated", False))
        except GitHubError as exc:
            if exc.status_code in (404, 409):
                return [], False
            raise

    def get_file(
        self, owner: str, repo: str, path: str, branch: str
    ) -> Optional[Dict[str, Any]]:
        try:
            encoded_path = "/".join(quote(part, safe="") for part in path.split("/"))
            return self.request(
                "GET",
                f"/repos/{quote(owner)}/{quote(repo)}/contents/{encoded_path}",
                params={"ref": branch},
            )
        except GitHubError as exc:
            if exc.status_code == 404 or "404" in str(exc):
                return None
            raise

    def read_text_file(
        self, owner: str, repo: str, path: str, branch: str, max_bytes: int = 256 * 1024
    ) -> Optional[str]:
        info = self.get_file(owner, repo, path, branch)
        if not info or info.get("type") != "file":
            return None
        if int(info.get("size") or 0) > max_bytes:
            return None
        content_b64 = info.get("content")
        if not content_b64:
            return None
        try:
            raw = base64.b64decode(content_b64)
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return None

    def put_file(
        self,
        owner: str,
        repo: str,
        path: str,
        content: str | bytes,
        branch: str,
        message: str,
    ) -> Dict[str, Any]:
        encoded_path = "/".join(quote(part, safe="") for part in path.split("/"))
        raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
        existing = self.get_file(owner, repo, path, branch)
        payload: Dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(raw_bytes).decode("ascii"),
            "branch": branch,
        }
        if existing and existing.get("sha"):
            payload["sha"] = existing["sha"]
        return self.request(
            "PUT",
            f"/repos/{quote(owner)}/{quote(repo)}/contents/{encoded_path}",
            json=payload,
        )

    def upload_local_project(
        self,
        owner: str,
        repo: str,
        branch: str,
        local_root: Path,
        rel_paths: List[str],
        commit_message: str = "Upload project files via APK Auto Builder",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> str:
        """Uploads a verified list of relative file paths into an empty or existing branch."""
        total = len(rel_paths)
        if total == 0:
            raise GitHubError("没有可上传的项目文件。")

        head_sha = self.latest_commit(owner, repo, branch)
        if head_sha is None:
            # Empty repository: GitHub Git Data API cannot create blobs/trees until 1st commit exists.
            for idx, rel in enumerate(rel_paths, start=1):
                if progress_cb:
                    progress_cb(idx, total, rel)
                raw = (local_root / rel).read_bytes()
                self.put_file(owner, repo, rel, raw, branch, f"{commit_message} ({rel})")
            return self.latest_commit(owner, repo, branch) or ""

        # Existing repo: create blobs + single atomic tree commit (never deletes existing untouched files because base_tree is used!)
        commit_obj = self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/git/commits/{head_sha}",
        )
        base_tree_sha = commit_obj["tree"]["sha"]

        tree_entries = []
        for idx, rel in enumerate(rel_paths, start=1):
            if progress_cb:
                progress_cb(idx, total, rel)
            raw = (local_root / rel).read_bytes()
            blob = self.request(
                "POST",
                f"/repos/{quote(owner)}/{quote(repo)}/git/blobs",
                json={
                    "content": base64.b64encode(raw).decode("ascii"),
                    "encoding": "base64",
                },
            )
            tree_entries.append(
                {
                    "path": rel.replace("\\", "/"),
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                }
            )

        new_tree = self.request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/git/trees",
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        new_commit = self.request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/git/commits",
            json={
                "message": commit_message,
                "tree": new_tree["sha"],
                "parents": [head_sha],
            },
        )
        self.request(
            "PATCH",
            f"/repos/{quote(owner)}/{quote(repo)}/git/refs/heads/{quote(branch, safe='')}",
            json={"sha": new_commit["sha"]},
        )
        return new_commit["sha"]

    # ---------- Actions, Workflows, Logs, Artifacts ----------

    def workflow_runs(
        self,
        owner: str,
        repo: str,
        workflow: str = "apk-build.yml",
        branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {"per_page": 10}
        if branch:
            params["branch"] = branch
        try:
            return self.request(
                "GET",
                f"/repos/{quote(owner)}/{quote(repo)}/actions/workflows/{quote(workflow)}/runs",
                params=params,
            )
        except GitHubError as exc:
            if exc.status_code == 404:
                return {"total_count": 0, "workflow_runs": [], "workflow_missing": True}
            raise

    def run_jobs(self, owner: str, repo: str, run_id: int) -> List[Dict[str, Any]]:
        data = self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/runs/{int(run_id)}/jobs",
        )
        return data.get("jobs", [])

    def artifacts(self, owner: str, repo: str, run_id: int) -> Dict[str, Any]:
        return self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/runs/{int(run_id)}/artifacts",
        )

    def download_artifact(self, owner: str, repo: str, artifact_id: int) -> bytes:
        r = self.s.get(
            f"{self.api_base}/repos/{quote(owner)}/{quote(repo)}/actions/artifacts/{int(artifact_id)}/zip",
            timeout=120,
            allow_redirects=True,
        )
        if not r.ok:
            raise GitHubError(
                f"下载 artifact 失败：HTTP {r.status_code}", status_code=r.status_code
            )
        return r.content

    def dispatch(
        self,
        owner: str,
        repo: str,
        branch: str,
        workflow: str = "apk-build.yml",
        inputs: Optional[Dict[str, str]] = None,
    ) -> None:
        payload: Dict[str, Any] = {"ref": branch}
        if inputs:
            payload["inputs"] = {k: str(v) for k, v in inputs.items() if v is not None}
        self.request(
            "POST",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/workflows/{quote(workflow)}/dispatches",
            json=payload,
        )

    # ---------- GitHub Actions Repository Secrets (for Release Signing) ----------

    def list_repo_secrets(self, owner: str, repo: str) -> List[str]:
        data = self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/secrets",
            params={"per_page": 100},
        )
        return [s["name"] for s in data.get("secrets", [])]

    def put_repo_secret(
        self, owner: str, repo: str, secret_name: str, secret_value: str
    ) -> None:
        try:
            from nacl import encoding, public
        except ImportError as exc:
            raise GitHubError(
                "缺少 PyNaCl 加密库，无法加密上传签名 Secrets。请安装 PyNaCl>=1.5。"
            ) from exc

        key_info = self.request(
            "GET",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/secrets/public-key",
        )
        public_key = public.PublicKey(
            key_info["key"].encode("utf-8"), encoding.Base64Encoder()
        )
        sealed_box = public.SealedBox(public_key)
        encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
        encrypted_b64 = base64.b64encode(encrypted).decode("ascii")

        self.request(
            "PUT",
            f"/repos/{quote(owner)}/{quote(repo)}/actions/secrets/{quote(secret_name)}",
            json={
                "encrypted_value": encrypted_b64,
                "key_id": key_info["key_id"],
            },
        )
