# 发布清单

这份文件是给维护者的发布前检查表，可以保留在仓库中。

## 首次发布到 GitHub

1. 在 GitHub 创建空仓库，例如 `LaunchBloom`，不要勾选自动生成 README、LICENSE 或 .gitignore。
2. 在本目录初始化并推送：

   ```bash
   git init
   git add .
   git status
   git commit -m "Initial release"
   git branch -M main
   git remote add origin https://github.com/<owner>/LaunchBloom.git
   git push -u origin main
   ```

3. 把微信收款码保存为 `assets/wxpay_qr.png`。README 会在 GitHub 上显示它；App 内不打包二维码，只保留爱发电入口。发布 Release 时也可以在说明末尾引用同一张图片。
4. 推送前确认 `git status` 中没有 `appmeta.json`、`groups.json`、`usage.json`、`settings.json`、`icons/`、`dist/` 或任何个人数据。

## 构建 Release

先在本机验证 Swift 能编译、应用能首次启动、服务退出后无残留进程：

```bash
LAUNCHBLOOM_REPO=https://github.com/<owner>/LaunchBloom ./build_release.sh
open dist/发射台.app
```

正式分发建议使用 Developer ID 签名并公证：

```bash
LAUNCHBLOOM_REPO=https://github.com/<owner>/LaunchBloom \
DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
NOTARY_PROFILE=<notarytool-keychain-profile> \
./build_release.sh
```

把 `dist/LaunchBloom-<版本>.zip` 和 `.zip.sha256` 上传到 GitHub Release。Release tag 使用 `v<版本>`，例如 `v1.0.0`。

## 发布前真机检查

- 删除或备份 `~/Library/Application Support/LaunchBloom/` 后首次启动，扫描期间窗口有进度提示，完成后自动进入面板。
- 从 LaunchPanel / LaunchDeck 旧数据目录升级时，分组和设置不丢失，旧目录不被删除。
- ⌘Q 退出后，活动监视器中没有残留的 `server.py`。
- 8778 被占用时应用能换端口启动，不会连到陌生服务。
- Shift + 左上角、⌘⌥L、Dock 图标都能唤出；热键冲突时有提示。
- 隐藏分组关闭、删除、隐藏面板后不会暴露私密应用。
- 检查更新能识别 `v1.0.0` 与 `1.0.0` 为同一版本。
