WORKFLOW_PATH = ".github/workflows/apk-build.yml"

WORKFLOW = r"""name: Build Android APK

on:
  push:
    branches:
      - "**"
  workflow_dispatch:

permissions:
  contents: read

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source
        uses: actions/checkout@v4

      - name: Detect project type
        id: detect
        shell: bash
        run: |
          if [ -f "./gradlew" ]; then
            echo "kind=native" >> "$GITHUB_OUTPUT"
          elif [ -f "./package.json" ]; then
            echo "kind=web" >> "$GITHUB_OUTPUT"
          else
            echo "无法识别项目：仓库根目录没有 gradlew 或 package.json"
            exit 1
          fi

      - name: Set up Java
        if: steps.detect.outputs.kind == 'native' || steps.detect.outputs.kind == 'web'
        uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: "17"

      - name: Set up Android SDK
        uses: android-actions/setup-android@v3

      - name: Build native Android project
        if: steps.detect.outputs.kind == 'native'
        shell: bash
        run: |
          chmod +x ./gradlew
          ./gradlew --no-daemon assembleDebug

      - name: Set up Node
        if: steps.detect.outputs.kind == 'web'
        uses: actions/setup-node@v4
        with:
          node-version: "20"
          cache: npm

      - name: Build Web project and wrap with Capacitor
        if: steps.detect.outputs.kind == 'web'
        shell: bash
        run: |
          if [ -f package-lock.json ]; then npm ci; else npm install; fi
          npm run build
          if [ ! -d dist ] && [ ! -d build ] && [ ! -d www ]; then
            echo "未找到 dist/build/www 构建目录，无法继续封装。"
            exit 1
          fi
          if [ ! -f capacitor.config.json ] && [ ! -f capacitor.config.ts ]; then
            node -e "const p=require('./package.json'); const n=(p.name||'android-app').replace(/[^a-zA-Z0-9-]/g,'-'); require('fs').writeFileSync('capacitor.config.json', JSON.stringify({appId:'com.example.'+n, appName:p.name||'Android App', webDir:require('fs').existsSync('dist')?'dist':(require('fs').existsSync('build')?'build':'www')}, null, 2))"
          fi
          npx --yes cap add android || true
          npx --yes cap sync android
          cd android
          chmod +x ./gradlew
          ./gradlew --no-daemon assembleDebug

      - name: Locate APK
        id: apk
        shell: bash
        run: |
          APK="$(find . -type f -path '*/build/outputs/apk/*/*.apk' | head -n 1)"
          if [ -z "$APK" ]; then
            echo "构建结束但没有找到 APK 文件。"
            exit 1
          fi
          mkdir -p output
          cp "$APK" output/app-debug.apk
          echo "path=output/app-debug.apk" >> "$GITHUB_OUTPUT"

      - name: Upload APK
        uses: actions/upload-artifact@v4
        with:
          name: android-apk
          path: output/app-debug.apk
          if-no-files-found: error
          retention-days: 30
"""
