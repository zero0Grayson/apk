WORKFLOW_PATH = ".github/workflows/apk-build.yml"
WORKFLOW_NAME = "Build Android APK"

WORKFLOW = r"""name: Build Android APK

on:
  push:
    branches:
      - "**"
  workflow_dispatch:
    inputs:
      project_type:
        description: "Project type (auto, native_android, flutter, expo, react_native, capacitor, cordova, web_package, static_html)"
        required: false
        default: "auto"
      working_dir:
        description: "Subdirectory containing project (default .)"
        required: false
        default: "."
      build_mode:
        description: "Build mode (debug or release)"
        required: false
        default: "debug"
      package_manager:
        description: "Node package manager (auto, npm, pnpm, yarn)"
        required: false
        default: "auto"
      java_version:
        description: "JDK version (auto, 11, 17, 21)"
        required: false
        default: "auto"
      app_id:
        description: "Android applicationId for Web/Static projects"
        required: false
        default: ""
      app_name:
        description: "Android app display name for Web/Static projects"
        required: false
        default: ""

permissions:
  contents: read

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source
        uses: actions/checkout@v4

      - name: Detect project type and build configuration
        id: cfg
        shell: bash
        env:
          INPUT_TYPE: ${{ inputs.project_type }}
          INPUT_DIR: ${{ inputs.working_dir }}
          INPUT_MODE: ${{ inputs.build_mode }}
          INPUT_PM: ${{ inputs.package_manager }}
          INPUT_JAVA: ${{ inputs.java_version }}
          INPUT_APP_ID: ${{ inputs.app_id }}
          INPUT_APP_NAME: ${{ inputs.app_name }}
          REPO_NAME: ${{ github.event.repository.name }}
        run: |
          python3 - <<'PY'
          import json, os, re
          from pathlib import Path

          root = Path(".").resolve()
          req_type = (os.environ.get("INPUT_TYPE") or "auto").strip()
          req_dir = (os.environ.get("INPUT_DIR") or ".").strip().strip("/") or "."
          build_mode = (os.environ.get("INPUT_MODE") or "debug").strip().lower()
          if build_mode not in ("debug", "release"):
              build_mode = "debug"
          req_pm = (os.environ.get("INPUT_PM") or "auto").strip().lower()
          req_java = (os.environ.get("INPUT_JAVA") or "auto").strip()
          req_app_id = (os.environ.get("INPUT_APP_ID") or "").strip()
          req_app_name = (os.environ.get("INPUT_APP_NAME") or "").strip()
          repo_name = os.environ.get("REPO_NAME") or "apkapp"

          IGNORE = {".git", "node_modules", ".gradle", "build", "dist", ".dart_tool", "__pycache__"}

          def sanitize_pkg(name: str) -> str:
              if req_app_id and re.match(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", req_app_id):
                  return req_app_id
              toks = re.findall(r"[a-z0-9]+", name.lower())
              clean = "".join(toks)[:24] or "app"
              if clean[0].isdigit():
                  clean = "a" + clean
              return f"com.apkbuilder.{clean}"

          def infer_java(d: Path) -> str:
              if req_java in ("11", "17", "21"):
                  return req_java
              texts = []
              for rel in ("build.gradle", "build.gradle.kts", "app/build.gradle", "app/build.gradle.kts",
                          "android/build.gradle", "android/build.gradle.kts", "android/app/build.gradle", "android/app/build.gradle.kts"):
                  p = d / rel
                  if p.is_file():
                      texts.append(p.read_text(encoding="utf-8", errors="replace"))
              combined = "\n".join(texts)
              if re.search(r"(VERSION_21|jvmToolchain\s*\(\s*21\s*\))", combined):
                  return "21"
              if re.search(r"(VERSION_11|jvmToolchain\s*\(\s*11\s*\))", combined):
                  return "11"
              for rel in ("gradle/wrapper/gradle-wrapper.properties", "android/gradle/wrapper/gradle-wrapper.properties"):
                  wp = d / rel
                  if wp.is_file():
                      m = re.search(r"gradle-(\d+)\.", wp.read_text(encoding="utf-8", errors="replace"))
                      if m and int(m.group(1)) < 7:
                          return "11"
              return "17"

          def detect_pm(d: Path, pkg: dict) -> str:
              if req_pm in ("npm", "pnpm", "yarn"):
                  return req_pm
              pm_field = str(pkg.get("packageManager") or "").lower()
              for name in ("pnpm", "yarn", "npm"):
                  if pm_field.startswith(name):
                      return name
              if (d / "pnpm-lock.yaml").is_file():
                  return "pnpm"
              if (d / "yarn.lock").is_file():
                  return "yarn"
              return "npm"

          def detect_in_dir(d: Path):
              if (d / "ProjectSettings" / "ProjectVersion.txt").is_file():
                  return ("unsupported_unity", "npm", "17", repo_name)
              if (d / "project.godot").is_file():
                  return ("unsupported_godot", "npm", "17", repo_name)
              if (d / "pubspec.yaml").is_file():
                  txt = (d / "pubspec.yaml").read_text(encoding="utf-8", errors="replace")
                  if "flutter:" in txt or "sdk: flutter" in txt:
                      m = re.search(r"^name:\s*([A-Za-z0-9_-]+)", txt, re.MULTILINE)
                      return ("flutter", "npm", infer_java(d), m.group(1) if m else repo_name)
              if (d / "package.json").is_file():
                  try:
                      pkg = json.loads((d / "package.json").read_text(encoding="utf-8", errors="replace"))
                  except Exception:
                      pkg = {}
                  deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
                  scripts = pkg.get("scripts") or {}
                  pm = detect_pm(d, pkg)
                  name = str(pkg.get("name") or repo_name)
                  if "expo" in deps or ((d / "app.json").is_file() and '"expo"' in (d / "app.json").read_text(encoding="utf-8", errors="replace")):
                      return ("expo", pm, infer_java(d), name)
                  if "react-native" in deps:
                      return ("react_native", pm, infer_java(d), name)
                  if "@capacitor/core" in deps or "@capacitor/android" in deps or (d / "capacitor.config.json").is_file() or (d / "capacitor.config.ts").is_file():
                      return ("capacitor", pm, infer_java(d), name)
                  if "cordova" in deps or "cordova-android" in deps or (d / "config.xml").is_file():
                      return ("cordova", pm, infer_java(d), name)
                  if "build" in scripts:
                      return ("web_package", pm, "17", name)
                  if (d / "index.html").is_file():
                      return ("static_html", pm, "17", name)
                  return ("web_package", pm, "17", name)
              if (d / "gradlew").is_file() or (d / "settings.gradle").is_file() or (d / "settings.gradle.kts").is_file() or (
                  ((d / "build.gradle").is_file() or (d / "build.gradle.kts").is_file()) and
                  ((d / "app" / "build.gradle").is_file() or (d / "app" / "build.gradle.kts").is_file() or (d / "src" / "main" / "AndroidManifest.xml").is_file())
              ):
                  return ("native_android", "npm", infer_java(d), repo_name)
              if (d / "index.html").is_file():
                  return ("static_html", "npm", "17", repo_name)
              return None

          chosen_dir = root if req_dir == "." else (root / req_dir)
          if not chosen_dir.is_dir():
              raise SystemExit(f"工作目录不存在：{req_dir}")

          if req_type != "auto":
              kind = req_type
              pkg = {}
              if (chosen_dir / "package.json").is_file():
                  try:
                      pkg = json.loads((chosen_dir / "package.json").read_text(encoding="utf-8", errors="replace"))
                  except Exception:
                      pass
              pm = detect_pm(chosen_dir, pkg)
              java_ver = infer_java(chosen_dir)
              app_name = req_app_name or str(pkg.get("name") or repo_name)
          else:
              found = detect_in_dir(chosen_dir)
              chosen_rel = req_dir
              if found is None and req_dir == ".":
                  # Search subdirectories up to depth 3
                  dirs = [root]
                  for depth in range(1, 4):
                      for p in sorted(root.glob("/".join(["*"] * depth))):
                          if p.is_dir() and not any(part in IGNORE for part in p.relative_to(root).parts):
                              dirs.append(p)
                  for cand in dirs[1:]:
                      res = detect_in_dir(cand)
                      if res is not None:
                          found = res
                          chosen_dir = cand
                          chosen_rel = cand.relative_to(root).as_posix()
                          break
              else:
                  chosen_rel = req_dir
              if found is None:
                  raise SystemExit("无法识别项目类型：未在根目录或子目录找到 gradlew、pubspec.yaml、package.json 或 index.html")
              kind, pm, java_ver, app_name = found
              req_dir = chosen_rel

          if kind == "unsupported_unity":
              raise SystemExit("检测到 Unity 项目：标准免费环境缺少 Unity Editor 与 License，暂不支持直接云端构建。")
          if kind == "unsupported_godot":
              raise SystemExit("检测到 Godot 项目：缺少 Godot Export Templates，暂不支持直接云端构建。")

          app_name = req_app_name or app_name or repo_name
          app_id = sanitize_pkg(app_name)
          out_path = os.environ["GITHUB_OUTPUT"]
          with open(out_path, "a", encoding="utf-8") as f:
              f.write(f"kind={kind}\n")
              f.write(f"workdir={req_dir}\n")
              f.write(f"pm={pm}\n")
              f.write(f"java_version={java_ver}\n")
              f.write(f"build_mode={build_mode}\n")
              f.write(f"app_id={app_id}\n")
              f.write(f"app_name={app_name}\n")
          print(f"Resolved config: kind={kind}, workdir={req_dir}, pm={pm}, java={java_ver}, mode={build_mode}, app_id={app_id}")
          PY

      - name: Set up Java
        uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: ${{ steps.cfg.outputs.java_version }}

      - name: Set up Android SDK
        uses: android-actions/setup-android@v3

      - name: Set up Gradle
        if: steps.cfg.outputs.kind == 'native_android'
        uses: gradle/actions/setup-gradle@v4

      - name: Set up Flutter
        if: steps.cfg.outputs.kind == 'flutter'
        uses: subosito/flutter-action@v2
        with:
          channel: stable
          cache: true

      - name: Set up Node.js
        if: steps.cfg.outputs.kind == 'expo' || steps.cfg.outputs.kind == 'react_native' || steps.cfg.outputs.kind == 'capacitor' || steps.cfg.outputs.kind == 'cordova' || steps.cfg.outputs.kind == 'web_package' || steps.cfg.outputs.kind == 'static_html'
        uses: actions/setup-node@v4
        with:
          node-version: "20"

      - name: Enable Corepack for pnpm/yarn
        if: steps.cfg.outputs.pm == 'pnpm' || steps.cfg.outputs.pm == 'yarn'
        shell: bash
        run: corepack enable

      - name: Prepare Release signing keystore
        id: sign
        if: steps.cfg.outputs.build_mode == 'release'
        shell: bash
        env:
          KS_B64: ${{ secrets.ANDROID_KEYSTORE_BASE64 }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          if [ -z "$KS_B64" ] || [ -z "$KS_PASS" ] || [ -z "$KEY_ALIAS" ]; then
            echo "::error::Release 构建需要在仓库 Secrets 中配置 ANDROID_KEYSTORE_BASE64、ANDROID_KEYSTORE_PASSWORD、ANDROID_KEY_ALIAS（以及可选 ANDROID_KEY_PASSWORD）。"
            exit 1
          fi
          echo "$KS_B64" | base64 --decode > "$RUNNER_TEMP/release.keystore"
          echo "keystore_path=$RUNNER_TEMP/release.keystore" >> "$GITHUB_OUTPUT"
          echo "has_signing=true" >> "$GITHUB_OUTPUT"

      - name: Build Native Android project
        if: steps.cfg.outputs.kind == 'native_android'
        shell: bash
        env:
          WORKDIR: ${{ steps.cfg.outputs.workdir }}
          MODE: ${{ steps.cfg.outputs.build_mode }}
          KS_PATH: ${{ steps.sign.outputs.keystore_path }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          cd "$WORKDIR"
          GRADLE_CMD="gradle"
          if [ -f "./gradlew" ]; then
            chmod +x ./gradlew
            GRADLE_CMD="./gradlew"
          fi
          if [ "$MODE" = "release" ]; then
            KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
            "$GRADLE_CMD" --no-daemon assembleRelease \
              -Pandroid.injected.signing.store.file="$KS_PATH" \
              -Pandroid.injected.signing.store.password="$KS_PASS" \
              -Pandroid.injected.signing.key.alias="$KEY_ALIAS" \
              -Pandroid.injected.signing.key.password="$KEY_PASS_FINAL"
          else
            "$GRADLE_CMD" --no-daemon assembleDebug
          fi

      - name: Build Flutter project
        if: steps.cfg.outputs.kind == 'flutter'
        shell: bash
        env:
          WORKDIR: ${{ steps.cfg.outputs.workdir }}
          MODE: ${{ steps.cfg.outputs.build_mode }}
          KS_PATH: ${{ steps.sign.outputs.keystore_path }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          cd "$WORKDIR"
          flutter pub get
          if [ ! -d "android" ]; then
            flutter create --platforms=android .
          fi
          if [ "$MODE" = "release" ]; then
            KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
            cat > android/key.properties <<EOF
          storePassword=$KS_PASS
          keyPassword=$KEY_PASS_FINAL
          keyAlias=$KEY_ALIAS
          storeFile=$KS_PATH
          EOF
            flutter build apk --release
          else
            flutter build apk --debug
          fi

      - name: Build Expo / React Native project
        if: steps.cfg.outputs.kind == 'expo' || steps.cfg.outputs.kind == 'react_native'
        shell: bash
        env:
          WORKDIR: ${{ steps.cfg.outputs.workdir }}
          KIND: ${{ steps.cfg.outputs.kind }}
          PM: ${{ steps.cfg.outputs.pm }}
          MODE: ${{ steps.cfg.outputs.build_mode }}
          KS_PATH: ${{ steps.sign.outputs.keystore_path }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          cd "$WORKDIR"
          if [ "$PM" = "pnpm" ]; then
            pnpm install --no-frozen-lockfile
          elif [ "$PM" = "yarn" ]; then
            yarn install
          elif [ -f package-lock.json ]; then
            npm ci
          else
            npm install
          fi
          if [ "$KIND" = "expo" ] && [ ! -d "android" ]; then
            npx --yes expo prebuild --platform android --non-interactive
          fi
          if [ ! -d "android" ]; then
            echo "::error::未找到 android 原生目录，无法编译 APK。"
            exit 1
          fi
          cd android
          chmod +x ./gradlew
          if [ "$MODE" = "release" ]; then
            KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
            ./gradlew --no-daemon assembleRelease \
              -Pandroid.injected.signing.store.file="$KS_PATH" \
              -Pandroid.injected.signing.store.password="$KS_PASS" \
              -Pandroid.injected.signing.key.alias="$KEY_ALIAS" \
              -Pandroid.injected.signing.key.password="$KEY_PASS_FINAL"
          else
            ./gradlew --no-daemon assembleDebug
          fi

      - name: Build Capacitor / Cordova project
        if: steps.cfg.outputs.kind == 'capacitor' || steps.cfg.outputs.kind == 'cordova'
        shell: bash
        env:
          WORKDIR: ${{ steps.cfg.outputs.workdir }}
          KIND: ${{ steps.cfg.outputs.kind }}
          PM: ${{ steps.cfg.outputs.pm }}
          MODE: ${{ steps.cfg.outputs.build_mode }}
          KS_PATH: ${{ steps.sign.outputs.keystore_path }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          cd "$WORKDIR"
          if [ "$PM" = "pnpm" ]; then
            pnpm install --no-frozen-lockfile
          elif [ "$PM" = "yarn" ]; then
            yarn install
          elif [ -f package-lock.json ]; then
            npm ci
          else
            npm install
          fi
          HAS_BUILD=$(node -e "const p=require('./package.json'); console.log(p.scripts && p.scripts.build ? '1' : '0')")
          if [ "$HAS_BUILD" = "1" ]; then
            $PM run build
          fi
          if [ "$KIND" = "cordova" ]; then
            if [ ! -d "platforms/android" ]; then
              npx --yes cordova platform add android --no-interactive
            fi
            if [ "$MODE" = "release" ]; then
              KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
              npx --yes cordova build android --release -- --keystore="$KS_PATH" --storePassword="$KS_PASS" --alias="$KEY_ALIAS" --password="$KEY_PASS_FINAL"
            else
              npx --yes cordova build android --debug
            fi
          else
            if [ ! -d "node_modules/@capacitor/android" ]; then
              npm install --no-save @capacitor/android
            fi
            if [ ! -d "android" ]; then
              npx --yes cap add android
            fi
            npx --yes cap sync android
            cd android
            chmod +x ./gradlew
            if [ "$MODE" = "release" ]; then
              KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
              ./gradlew --no-daemon assembleRelease \
                -Pandroid.injected.signing.store.file="$KS_PATH" \
                -Pandroid.injected.signing.store.password="$KS_PASS" \
                -Pandroid.injected.signing.key.alias="$KEY_ALIAS" \
                -Pandroid.injected.signing.key.password="$KEY_PASS_FINAL"
            else
              ./gradlew --no-daemon assembleDebug
            fi
          fi

      - name: Build Web / Static HTML project with Capacitor wrapper
        if: steps.cfg.outputs.kind == 'web_package' || steps.cfg.outputs.kind == 'static_html'
        shell: bash
        env:
          WORKDIR: ${{ steps.cfg.outputs.workdir }}
          KIND: ${{ steps.cfg.outputs.kind }}
          PM: ${{ steps.cfg.outputs.pm }}
          MODE: ${{ steps.cfg.outputs.build_mode }}
          APP_ID: ${{ steps.cfg.outputs.app_id }}
          APP_NAME: ${{ steps.cfg.outputs.app_name }}
          KS_PATH: ${{ steps.sign.outputs.keystore_path }}
          KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
          KEY_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
          KEY_PASS: ${{ secrets.ANDROID_KEY_PASSWORD }}
        run: |
          SRC_ABS="$(cd "$WORKDIR" && pwd)"
          WEB_OUT=""
          if [ "$KIND" = "web_package" ]; then
            cd "$SRC_ABS"
            if [ "$PM" = "pnpm" ]; then
              pnpm install --no-frozen-lockfile
            elif [ "$PM" = "yarn" ]; then
              yarn install
            elif [ -f package-lock.json ]; then
              npm ci
            else
              npm install
            fi
            HAS_BUILD=$(node -e "const p=require('./package.json'); console.log(p.scripts && p.scripts.build ? '1' : '0')")
            if [ "$HAS_BUILD" = "1" ]; then
              $PM run build
            fi
            for candidate in dist build out www .output/public; do
              if [ -d "$SRC_ABS/$candidate" ]; then
                WEB_OUT="$SRC_ABS/$candidate"
                break
              fi
            done
            if [ -z "$WEB_OUT" ] && [ -f "$SRC_ABS/index.html" ]; then
              WEB_OUT="$SRC_ABS"
            fi
            if [ -z "$WEB_OUT" ]; then
              echo "::error::Web 构建完成但未找到 dist/build/out/www/.output/public 输出目录。"
              exit 1
            fi
          else
            WEB_OUT="$SRC_ABS"
          fi

          WRAPPER="$RUNNER_TEMP/cap_wrapper"
          rm -rf "$WRAPPER"
          mkdir -p "$WRAPPER/www"
          WEB_OUT="$WEB_OUT" WRAPPER_DIR="$WRAPPER" python3 - <<'PY'
          import os, shutil
          from pathlib import Path
          src = Path(os.environ["WEB_OUT"])
          dst = Path(os.environ["WRAPPER_DIR"]) / "www"
          ignore = shutil.ignore_patterns(".git", "node_modules", ".github", "__pycache__", "*.apk", "*.keystore")
          shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignore)
          PY

          cd "$WRAPPER"
          npm init -y >/dev/null
          npm install @capacitor/core@6 @capacitor/cli@6 @capacitor/android@6
          node -e "require('fs').writeFileSync('capacitor.config.json', JSON.stringify({appId: process.env.APP_ID, appName: process.env.APP_NAME, webDir: 'www', server: {androidScheme: 'https'}}, null, 2))"
          npx cap add android
          npx cap sync android
          python3 - <<'PY'
          from pathlib import Path
          manifest = Path("android/app/src/main/AndroidManifest.xml")
          if manifest.is_file():
              txt = manifest.read_text(encoding="utf-8")
              if 'usesCleartextTraffic' not in txt:
                  txt = txt.replace('<application', '<application android:usesCleartextTraffic="true"', 1)
              if 'android.permission.INTERNET' not in txt:
                  txt = txt.replace('<manifest', '<manifest xmlns:android="http://schemas.android.com/apk/res/android"', 1) if 'xmlns:android' not in txt else txt
                  txt = txt.replace('</manifest>', '    <uses-permission android:name="android.permission.INTERNET" />\n</manifest>', 1)
              manifest.write_text(txt, encoding="utf-8")
          PY
          cd android
          chmod +x ./gradlew
          if [ "$MODE" = "release" ]; then
            KEY_PASS_FINAL="${KEY_PASS:-$KS_PASS}"
            ./gradlew --no-daemon assembleRelease \
              -Pandroid.injected.signing.store.file="$KS_PATH" \
              -Pandroid.injected.signing.store.password="$KS_PASS" \
              -Pandroid.injected.signing.key.alias="$KEY_ALIAS" \
              -Pandroid.injected.signing.key.password="$KEY_PASS_FINAL"
          else
            ./gradlew --no-daemon assembleDebug
          fi

      - name: Locate generated APKs
        shell: bash
        run: |
          python3 - <<'PY'
          import os, shutil
          from pathlib import Path

          roots = [Path(".").resolve()]
          wrapper = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "cap_wrapper"
          if wrapper.is_dir():
              roots.append(wrapper)

          found = []
          for r in roots:
              for p in r.rglob("*.apk"):
                  low = p.name.lower()
                  if "androidtest" in low or "unaligned" in low:
                      continue
                  if "outputs" in p.parts or "apk" in p.parts:
                      found.append(p)

          if not found:
              raise SystemExit("构建结束但未找到任何可安装的 APK 文件。")

          out_dir = Path("output_apks")
          out_dir.mkdir(parents=True, exist_ok=True)
          used_names = set()
          for idx, src in enumerate(found, start=1):
              name = src.name
              if name in used_names:
                  name = f"{src.stem}-{idx}{src.suffix}"
              used_names.add(name)
              shutil.copy2(src, out_dir / name)
              print(f"Collected APK: {src} -> output_apks/{name}")
          PY

      - name: Upload APK artifacts
        uses: actions/upload-artifact@v4
        with:
          name: android-apk
          path: output_apks/*.apk
          if-no-files-found: error
          retention-days: 30
"""
