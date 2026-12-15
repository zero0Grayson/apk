import requests
from urllib.parse import quote

API = "https://api.github.com"

class GitHubError(Exception):
    pass

class GitHubClient:
    def __init__(self, token):
        self.token = token.strip()
        self.s = requests.Session()
        self.s.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "APK-Auto-Builder"
        })

    def request(self, method, path, **kwargs):
        r = self.s.request(method, API + path, timeout=30, **kwargs)
        if not r.ok:
            try:
                detail = r.json().get("message", r.text)
            except Exception:
                detail = r.text
            raise GitHubError(f"GitHub 返回 {r.status_code}: {detail}")
        if r.status_code == 204:
            return None
        return r.json()

    def user(self):
        return self.request("GET", "/user")

    def repos(self):
        items = []
        page = 1
        while page <= 5:
            data = self.request("GET", "/user/repos", params={
                "per_page": 100, "page": page, "sort": "updated", "affiliation": "owner,collaborator,organization_member"
            })
            items.extend(data)
            if len(data) < 100:
                break
            page += 1
        return items

    def default_branch(self, owner, repo):
        return self.request("GET", f"/repos/{owner}/{repo}")["default_branch"]

    def latest_commit(self, owner, repo, branch):
        data = self.request("GET", f"/repos/{owner}/{repo}/commits/{quote(branch, safe='')}")
        return data["sha"]

    def get_file(self, owner, repo, path, branch):
        try:
            return self.request("GET", f"/repos/{owner}/{repo}/contents/{path}",
                                params={"ref": branch})
        except GitHubError as e:
            if "404" in str(e):
                return None
            raise

    def put_file(self, owner, repo, path, content, branch, message):
        import base64
        existing = self.get_file(owner, repo, path, branch)
        payload = {
            "message": message,
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "branch": branch
        }
        if existing and existing.get("sha"):
            payload["sha"] = existing["sha"]
        return self.request("PUT", f"/repos/{owner}/{repo}/contents/{path}", json=payload)

    def workflow_runs(self, owner, repo, workflow="apk-build.yml"):
        return self.request("GET", f"/repos/{owner}/{repo}/actions/workflows/{workflow}/runs",
                            params={"per_page": 10})

    def artifacts(self, owner, repo, run_id):
        return self.request("GET", f"/repos/{owner}/{repo}/actions/runs/{run_id}/artifacts")

    def download_artifact(self, owner, repo, artifact_id):
        # GitHub redirects this authenticated request to a temporary archive URL.
        r = self.s.get(f"{API}/repos/{owner}/{repo}/actions/artifacts/{artifact_id}/zip",
                       timeout=90, allow_redirects=True)
        if not r.ok:
            raise GitHubError(f"下载 artifact 失败：HTTP {r.status_code}")
        return r.content

    def dispatch(self, owner, repo, branch):
        self.request("POST", f"/repos/{owner}/{repo}/actions/workflows/apk-build.yml/dispatches",
                     json={"ref": branch})
