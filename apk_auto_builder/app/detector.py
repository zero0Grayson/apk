import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

PROJECT_TYPE_LABELS: Dict[str, str] = {
    "native_android": "Android 原生 (Kotlin/Java + Gradle)",
    "flutter": "Flutter 跨平台项目",
    "expo": "React Native / Expo 项目",
    "react_native": "React Native 项目",
    "capacitor": "Capacitor 混合应用",
    "cordova": "Cordova / Ionic 项目",
    "web_package": "前端 Web 项目 (npm/pnpm/yarn -> Capacitor 封装)",
    "static_html": "纯静态网页项目 (HTML/CSS/JS -> Capacitor 封装)",
    "unsupported_unity": "Unity 游戏项目（不兼容标准免配置云端编译）",
    "unsupported_godot": "Godot 游戏项目（不兼容标准免配置云端编译）",
    "unknown": "未识别的项目结构",
}

IGNORED_DIRS: Set[str] = {
    ".git",
    ".svn",
    "node_modules",
    ".gradle",
    "build",
    "dist",
    ".dart_tool",
    "__pycache__",
    ".idea",
    ".vscode",
    ".next",
    ".nuxt",
    ".output",
    "Pods",
}

UPLOAD_SKIP_DIRS: Set[str] = IGNORED_DIRS | {".venv", "venv", "env", ".expo"}
UPLOAD_SENSITIVE_NAMES: Set[str] = {".env", ".env.local", ".env.production", "key.properties"}
UPLOAD_SENSITIVE_EXTS: Set[str] = {".jks", ".keystore", ".p12", ".pem", ".key"}


@dataclass
class DetectedProject:
    project_type: str
    working_dir: str = "."
    package_manager: str = "npm"
    java_version: str = "17"
    app_name: str = ""
    app_id: str = ""
    web_build_dir: str = ""
    has_gradlew: bool = False
    has_android_dir: bool = False
    supported: bool = True
    confidence: int = 80
    notes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return PROJECT_TYPE_LABELS.get(self.project_type, self.project_type)


@dataclass
class DetectionReport:
    primary: DetectedProject
    candidates: List[DetectedProject] = field(default_factory=list)
    workflow_installed: bool = False
    truncated: bool = False
    total_files: int = 0


def sanitize_java_package_id(raw_name: str) -> str:
    """Produces a guaranteed-valid Android applicationId like com.apkbuilder.myapp."""
    tokens = re.findall(r"[a-z0-9]+", (raw_name or "").lower())
    clean = "".join(tokens)[:24] or "app"
    if clean[0].isdigit():
        clean = "a" + clean
    return f"com.apkbuilder.{clean}"


def _infer_java_from_gradle(
    gradle_texts: List[str], wrapper_text: Optional[str]
) -> str:
    combined = "\n".join(t for t in gradle_texts if t)
    if re.search(r"(VERSION_21|jvmToolchain\s*\(\s*21\s*\)|JavaLanguageVersion\.of\(\s*21\s*\))", combined):
        return "21"
    if re.search(r"(VERSION_17|jvmToolchain\s*\(\s*17\s*\)|JavaLanguageVersion\.of\(\s*17\s*\))", combined):
        return "17"
    if re.search(r"(VERSION_11|jvmToolchain\s*\(\s*11\s*\)|JavaLanguageVersion\.of\(\s*11\s*\))", combined):
        return "11"

    if wrapper_text:
        m = re.search(r"gradle-(\d+)\.(\d+)", wrapper_text)
        if m:
            major = int(m.group(1))
            if major < 7:
                return "11"
            if major >= 8:
                return "17"

    agp = re.search(
        r"(?:com\.android\.tools\.build:gradle:|com\.android\.application[\"']?\s+version\s+[\"'])(\d+)\.(\d+)",
        combined,
    )
    if agp:
        major = int(agp.group(1))
        if major <= 4:
            return "11"
        return "17"
    return "17"


def _detect_package_manager(dir_files: Set[str], pkg_json: Dict) -> str:
    pm_field = str(pkg_json.get("packageManager") or "").lower()
    if pm_field.startswith("pnpm"):
        return "pnpm"
    if pm_field.startswith("yarn"):
        return "yarn"
    if pm_field.startswith("npm"):
        return "npm"
    if "pnpm-lock.yaml" in dir_files:
        return "pnpm"
    if "yarn.lock" in dir_files:
        return "yarn"
    return "npm"


def _join_rel(directory: str, name: str) -> str:
    if directory in ("", "."):
        return name
    return f"{directory.rstrip('/')}/{name}"


def _is_ignored_path(rel_path: str) -> bool:
    parts = rel_path.strip("/").split("/")
    return any(p in IGNORED_DIRS for p in parts[:-1])


def analyze_file_tree(
    file_paths: List[str],
    read_file: Callable[[str], Optional[str]],
    repo_name: str = "app",
    truncated: bool = False,
) -> DetectionReport:
    """Core project type detector working across root and subdirectories."""
    clean_paths = [
        p.strip("/") for p in file_paths if p and not _is_ignored_path(p)
    ]
    workflow_installed = ".github/workflows/apk-build.yml" in clean_paths

    # Group immediate filenames by directory
    by_dir: Dict[str, Set[str]] = {}
    all_set = set(clean_paths)
    for p in clean_paths:
        if "/" in p:
            parent, name = p.rsplit("/", 1)
        else:
            parent, name = ".", p
        depth = 0 if parent == "." else parent.count("/") + 1
        if depth <= 3:
            by_dir.setdefault(parent, set()).add(name)

    candidates: List[DetectedProject] = []

    # 1. Check Unity / Godot warnings first across top directories
    dirs_to_scan = sorted(
        set(by_dir.keys()) | {"."},
        key=lambda d: (0 if d == "." else d.count("/") + 1, d),
    )
    for d in dirs_to_scan:
        names = by_dir.get(d, set())
        if (
            _join_rel(d, "ProjectSettings/ProjectVersion.txt") in all_set
            or _join_rel(d, "ProjectSettings/EditorSettings.asset") in all_set
        ):
            candidates.append(
                DetectedProject(
                    project_type="unsupported_unity",
                    working_dir=d,
                    supported=False,
                    confidence=95,
                    notes=["检测到 Unity ProjectSettings 目录。"],
                    warnings=[
                        "Unity 项目需要 Unity Editor、授权激活与 Android Build Support 模块，标准免费 GitHub Actions 无法直接开箱构建。",
                        "建议在 Unity 本地导出 Android Gradle 工程，或配置专用 GameCI + Unity License Secrets。",
                    ],
                )
            )
        if "project.godot" in names:
            candidates.append(
                DetectedProject(
                    project_type="unsupported_godot",
                    working_dir=d,
                    supported=False,
                    confidence=95,
                    notes=["检测到 project.godot 配置文件。"],
                    warnings=[
                        "Godot 项目需要对应版本的 Godot Engine 与 Android Export Templates 及签名配置，目前不在免配置自动编译范围内。",
                    ],
                )
            )

    # 2. Check Flutter projects (pubspec.yaml)
    for d, names in sorted(by_dir.items(), key=lambda x: (0 if x[0] == "." else x[0].count("/") + 1, x[0])):
        if "pubspec.yaml" in names:
            pub_text = read_file(_join_rel(d, "pubspec.yaml")) or ""
            if "flutter:" in pub_text or "sdk: flutter" in pub_text:
                has_android = _join_rel(d, "android/build.gradle") in all_set or _join_rel(d, "android/build.gradle.kts") in all_set
                wrapper = read_file(_join_rel(d, "android/gradle/wrapper/gradle-wrapper.properties"))
                gradle_a = read_file(_join_rel(d, "android/build.gradle")) or read_file(_join_rel(d, "android/build.gradle.kts")) or ""
                gradle_b = read_file(_join_rel(d, "android/app/build.gradle")) or read_file(_join_rel(d, "android/app/build.gradle.kts")) or ""
                java_ver = _infer_java_from_gradle([gradle_a, gradle_b], wrapper)
                m_name = re.search(r"^name:\s*([A-Za-z0-9_-]+)", pub_text, re.MULTILINE)
                app_name = m_name.group(1) if m_name else repo_name
                notes = ["检测到 Flutter pubspec.yaml。"]
                warnings = []
                if not has_android:
                    warnings.append("仓库中未包含 android/ 目录，云端构建时将自动执行 flutter create --platforms=android 生成。")
                candidates.append(
                    DetectedProject(
                        project_type="flutter",
                        working_dir=d,
                        java_version=java_ver,
                        app_name=app_name,
                        has_android_dir=has_android,
                        has_gradlew=_join_rel(d, "android/gradlew") in all_set,
                        confidence=96 if d == "." else 90,
                        notes=notes,
                        warnings=warnings,
                    )
                )

    # 3. Check package.json projects (Expo / React Native / Capacitor / Cordova / Web)
    for d, names in sorted(by_dir.items(), key=lambda x: (0 if x[0] == "." else x[0].count("/") + 1, x[0])):
        if "package.json" not in names:
            continue
        raw_pkg = read_file(_join_rel(d, "package.json"))
        pkg: Dict = {}
        if raw_pkg:
            try:
                pkg = json.loads(raw_pkg)
            except Exception:
                pkg = {}
        deps: Dict[str, str] = {}
        deps.update(pkg.get("dependencies") or {})
        deps.update(pkg.get("devDependencies") or {})
        scripts: Dict[str, str] = pkg.get("scripts") or {}
        pm = _detect_package_manager(names, pkg)
        pkg_name = str(pkg.get("name") or repo_name)
        has_android = (
            _join_rel(d, "android/build.gradle") in all_set
            or _join_rel(d, "android/build.gradle.kts") in all_set
            or _join_rel(d, "android/gradlew") in all_set
        )
        wrapper = read_file(_join_rel(d, "android/gradle/wrapper/gradle-wrapper.properties"))
        gradle_root = read_file(_join_rel(d, "android/build.gradle")) or read_file(_join_rel(d, "android/build.gradle.kts")) or ""
        java_ver = _infer_java_from_gradle([gradle_root], wrapper)

        if "expo" in deps or "app.json" in names or "app.config.js" in names or "app.config.ts" in names:
            is_expo = "expo" in deps
            if not is_expo:
                app_json_txt = read_file(_join_rel(d, "app.json")) or ""
                is_expo = '"expo"' in app_json_txt
            if is_expo:
                notes = [f"检测到 Expo 依赖，包管理器：{pm}。"]
                warnings = []
                if not has_android:
                    notes.append("未提交 android/ 目录，构建时将自动运行 npx expo prebuild --platform android。")
                candidates.append(
                    DetectedProject(
                        project_type="expo",
                        working_dir=d,
                        package_manager=pm,
                        java_version=java_ver,
                        app_name=pkg_name,
                        has_android_dir=has_android,
                        has_gradlew=_join_rel(d, "android/gradlew") in all_set,
                        confidence=94 if d == "." else 88,
                        notes=notes,
                        warnings=warnings,
                    )
                )
                continue

        if "react-native" in deps:
            notes = [f"检测到 React Native 依赖，包管理器：{pm}。"]
            warnings = []
            if not has_android:
                warnings.append("未在仓库中找到 android/ 目录，纯 RN 项目需要 android 原生工程才能编译 APK。")
            candidates.append(
                DetectedProject(
                    project_type="react_native",
                    working_dir=d,
                    package_manager=pm,
                    java_version=java_ver,
                    app_name=pkg_name,
                    has_android_dir=has_android,
                    has_gradlew=_join_rel(d, "android/gradlew") in all_set,
                    confidence=93 if d == "." else 87,
                    notes=notes,
                    warnings=warnings,
                )
            )
            continue

        if (
            "@capacitor/core" in deps
            or "@capacitor/android" in deps
            or "capacitor.config.json" in names
            or "capacitor.config.ts" in names
            or "capacitor.config.mjs" in names
        ):
            candidates.append(
                DetectedProject(
                    project_type="capacitor",
                    working_dir=d,
                    package_manager=pm,
                    java_version=java_ver,
                    app_name=pkg_name,
                    app_id=sanitize_java_package_id(pkg_name),
                    has_android_dir=has_android,
                    has_gradlew=_join_rel(d, "android/gradlew") in all_set,
                    confidence=92 if d == "." else 86,
                    notes=[f"检测到 Capacitor 项目，包管理器：{pm}。"],
                )
            )
            continue

        if "cordova" in deps or "cordova-android" in deps or "config.xml" in names:
            candidates.append(
                DetectedProject(
                    project_type="cordova",
                    working_dir=d,
                    package_manager=pm,
                    java_version=java_ver,
                    app_name=pkg_name,
                    has_android_dir=has_android or (_join_rel(d, "platforms/android/gradlew") in all_set),
                    confidence=90 if d == "." else 84,
                    notes=[f"检测到 Cordova / Ionic 项目，包管理器：{pm}。"],
                )
            )
            continue

        # Generic Web package.json
        has_build = "build" in scripts
        notes = [f"检测到 Web 前端项目（包管理器：{pm}）。"]
        warnings = []
        if has_build:
            notes.append(f"构建命令：{pm} run build（脚本：{scripts.get('build')}）")
        elif "index.html" in names:
            notes.append("未定义 build 脚本，但存在 index.html，将按静态站点或直接封装处理。")
        else:
            warnings.append("package.json 中未检测到 build 脚本，若无法生成 dist/build/www 目录则需手动确认。")

        candidates.append(
            DetectedProject(
                project_type="web_package" if has_build or "index.html" not in names else "static_html",
                working_dir=d,
                package_manager=pm,
                java_version="17",
                app_name=pkg_name,
                app_id=sanitize_java_package_id(pkg_name),
                confidence=84 if (has_build and d == ".") else 75,
                notes=notes,
                warnings=warnings,
            )
        )

    # 4. Check Native Android Gradle projects (not inside an already detected RN/Flutter/Expo/Capacitor android/ folder)
    owned_android_dirs = {
        _join_rel(c.working_dir, "android")
        for c in candidates
        if c.project_type in ("flutter", "expo", "react_native", "capacitor")
    }
    for d, names in sorted(by_dir.items(), key=lambda x: (0 if x[0] == "." else x[0].count("/") + 1, x[0])):
        if d in owned_android_dirs:
            continue
        is_gradle_root = (
            "gradlew" in names
            or "settings.gradle" in names
            or "settings.gradle.kts" in names
            or (
                ("build.gradle" in names or "build.gradle.kts" in names)
                and (
                    _join_rel(d, "app/build.gradle") in all_set
                    or _join_rel(d, "app/build.gradle.kts") in all_set
                    or _join_rel(d, "src/main/AndroidManifest.xml") in all_set
                    or _join_rel(d, "app/src/main/AndroidManifest.xml") in all_set
                )
            )
        )
        if not is_gradle_root:
            continue
        # Skip sub-module dirs if parent is already a native_android project
        parent_dirs = [p for p in candidates if p.project_type == "native_android" and d.startswith(p.working_dir + "/")]
        if parent_dirs:
            continue

        wrapper = read_file(_join_rel(d, "gradle/wrapper/gradle-wrapper.properties"))
        gradle_top = read_file(_join_rel(d, "build.gradle")) or read_file(_join_rel(d, "build.gradle.kts")) or ""
        gradle_app = read_file(_join_rel(d, "app/build.gradle")) or read_file(_join_rel(d, "app/build.gradle.kts")) or ""
        java_ver = _infer_java_from_gradle([gradle_top, gradle_app], wrapper)
        has_gradlew = "gradlew" in names
        notes = [f"检测到 Android Gradle 原生工程，推荐 JDK {java_ver}。"]
        warnings = []
        if not has_gradlew:
            warnings.append("目录中缺少 gradlew，云端构建将自动使用环境内置 Gradle。")
        candidates.append(
            DetectedProject(
                project_type="native_android",
                working_dir=d,
                java_version=java_ver,
                app_name=repo_name,
                has_gradlew=has_gradlew,
                has_android_dir=True,
                confidence=97 if d == "." else 91,
                notes=notes,
                warnings=warnings,
            )
        )

    # 5. Pure static HTML/CSS/JS fallback (index.html without package.json)
    for d, names in sorted(by_dir.items(), key=lambda x: (0 if x[0] == "." else x[0].count("/") + 1, x[0])):
        if "index.html" in names and not any(c.working_dir == d for c in candidates):
            # Ignore build output folders that happen to sit under a web_package dir
            if any(d.startswith((c.working_dir + "/" if c.working_dir != "." else "") + out) for c in candidates for out in ("dist", "build", "www", "out")):
                continue
            candidates.append(
                DetectedProject(
                    project_type="static_html",
                    working_dir=d,
                    java_version="17",
                    app_name=repo_name,
                    app_id=sanitize_java_package_id(repo_name),
                    confidence=80 if d == "." else 70,
                    notes=["检测到纯静态 HTML/CSS/JS 项目（无 package.json），云端将直接通过 Capacitor 封装为 APK。"],
                )
            )

    if not candidates:
        primary = DetectedProject(
            project_type="unknown",
            working_dir=".",
            supported=False,
            confidence=0,
            notes=["未在仓库根目录或常见子目录中找到 Android / Flutter / RN / Web 工程标志文件。"],
            warnings=["如果工程位于较深子目录，可在下方手动填写构建子目录与项目类型。"],
        )
    else:
        # Prefer supported & root-level & higher confidence
        candidates.sort(
            key=lambda c: (
                1 if c.supported else 0,
                1 if c.working_dir == "." else 0,
                c.confidence,
            ),
            reverse=True,
        )
        primary = candidates[0]

    return DetectionReport(
        primary=primary,
        candidates=candidates,
        workflow_installed=workflow_installed,
        truncated=truncated,
        total_files=len(clean_paths),
    )


def detect_remote_repo(client, owner: str, repo: str, branch: str) -> DetectionReport:
    """Scans a GitHub repository remotely using Git Trees + targeted file reads."""
    items, truncated = client.tree(owner, repo, branch)
    if not items:
        return DetectionReport(
            primary=DetectedProject(
                project_type="unknown",
                supported=False,
                confidence=0,
                notes=["该仓库或分支当前为空（没有任何提交文件）。"],
                warnings=["请先推送代码或使用“上传本地项目”功能上传项目源码。"],
            ),
            candidates=[],
            workflow_installed=False,
            truncated=False,
            total_files=0,
        )

    blob_paths = [it["path"] for it in items if it.get("type") == "blob"]
    cache: Dict[str, Optional[str]] = {}

    def read_remote(path: str) -> Optional[str]:
        norm = path.strip("/")
        if norm not in cache:
            if norm not in blob_paths:
                cache[norm] = None
            else:
                cache[norm] = client.read_text_file(owner, repo, norm, branch)
        return cache[norm]

    return analyze_file_tree(blob_paths, read_remote, repo_name=repo, truncated=truncated)


def detect_local_dir(local_root: str | Path) -> DetectionReport:
    root = Path(local_root).resolve()
    rel_files: List[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if _is_ignored_path(rel):
            continue
        rel_files.append(rel)

    def read_local(path: str) -> Optional[str]:
        target = root / path.strip("/")
        if not target.is_file() or target.stat().st_size > 256 * 1024:
            return None
        return target.read_text(encoding="utf-8", errors="replace")

    return analyze_file_tree(rel_files, read_local, repo_name=root.name, truncated=False)


def collect_uploadable_files(
    local_root: str | Path, max_file_mb: int = 25
) -> Tuple[List[str], List[str]]:
    """Collects safe files to upload from a local folder, skipping secrets and heavy build artifacts."""
    root = Path(local_root).resolve()
    upload_list: List[str] = []
    skipped_sensitive: List[str] = []
    max_bytes = max_file_mb * 1024 * 1024

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if any(part in UPLOAD_SKIP_DIRS for part in parts[:-1]):
            continue
        name = p.name
        if name in UPLOAD_SENSITIVE_NAMES or p.suffix.lower() in UPLOAD_SENSITIVE_EXTS:
            skipped_sensitive.append(rel)
            continue
        if p.suffix.lower() in (".apk", ".aab", ".exe"):
            continue
        if p.stat().st_size > max_bytes:
            skipped_sensitive.append(f"{rel} (超过 {max_file_mb}MB 已跳过)")
            continue
        upload_list.append(rel)

    return upload_list, skipped_sensitive
