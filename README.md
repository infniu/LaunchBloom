# 🚀 发射台 · LaunchBloom

**App 太多记不住？发射台帮你想起来，一触即发。**

> Too many apps to remember? LaunchBloom tells you what each one does — and launches it in seconds.

<!-- 建议在这里放两张截图：主界面 + 悬停提示（<img src="assets/screenshot.png" width="720">） -->

你的 Mac 里是不是也装了上百个 App？

有些是每天必开的主力工具，有些是几个月前为了解决一个小问题临时装的。时间一久，只记得图标，却想不起它到底是干什么的。普通 Launchpad 只能显示图标和名字，既不告诉你用途，也不知道你到底常用哪些、不常用哪些。最后，应用越装越多，找起来反而越来越慢。

**发射台 LaunchBloom 就是为了解决这个问题而生的。**

它会自动扫描你 Mac 上的应用，按用途分组，并为每个 App 标注一句话用途。你可以按名称、用途或标签搜索——哪怕忘了应用叫什么，只要记得"我要截图""我要翻译""我要处理 PDF"，也能马上找到它。

每个 App 还会根据你的真实启动频次自动变色：常开的变"热"，久不开的慢慢变"冷"。哪些是主力工具、哪些已经吃灰，一眼就能看出来。

需要启动时，按住 Shift 把鼠标移到屏幕角落，或按下 ⌘⌥L，面板瞬间唤出；找到目标，一点即发。

**发射台不只是一个 Launchpad 替代品，更是你的 Mac 应用管理器。**

macOS 26 Tahoe 移除了经典 Launchpad 的应用分组功能，LaunchBloom 把它带回来，并且做得更懂你：本地运行、开箱即用、不建账号、不上传数据。

## 核心卖点

- **一眼知道用途**：每个 App 都有一句话用途说明，再也不用对着陌生图标猜它是干什么的。
- **按用途找应用**：忘了名字没关系，搜"截图""翻译""代理""PDF"，照样能找到。
- **使用频次可视化**：常开的 App 颜色变热，长期不用的慢慢变冷，主力工具和吃灰应用一目了然。
- **自动分组，开箱即用**：首次启动自动扫描并分类，不需要手动把上百个 App 一个个拖进文件夹。
- **秒唤出、秒启动**：触发角、全局快捷键、Dock 图标三种唤出方式，找到目标一点即发。
- **分组自由管理**：拖拽归类、调整顺序、编辑用途、图标走马灯、隐藏私密应用，按你的习惯组织。
- **自动感知变化**：新装或卸载 App 后自动刷新，不需要手动维护清单。
- **本地优先**：应用清单、分组和使用记录都保存在本机，不需要账号。

## 开发初衷

我开发 LaunchBloom 的初衷很简单：我的 Mac 里 App 太多了。

很多应用当时装的时候很清楚它是干什么的，过几个月再看到，只剩一个眼熟的图标。普通 Launchpad 只能告诉我它叫什么，却不能告诉我它有什么用，更不知道我到底常不常用它。

所以我做了发射台：每个 App 都标注用途，按场景分组，按真实使用频次变色。忘了名字，就按用途搜；想启动，就用触发角或快捷键瞬间唤出。

**App 再多，也不用靠记性管理。**

## 系统要求

- macOS 26 Tahoe 或更高版本
- Python 3。当前版本使用系统 `/usr/bin/python3` 运行本地服务；如果 Mac 没有安装 Xcode Command Line Tools，首次启动可能提示安装。也可以在终端运行 `xcode-select --install` 后再打开 LaunchBloom。

## 安装

1. 从 GitHub Releases 下载 `LaunchBloom-<版本>.zip` 并解压。
2. 把 `发射台.app` 拖到「应用程序」文件夹。
3. 打开应用。首次启动会扫描应用并生成分组；如果部分应用缺少用途说明，会**弹窗询问是否联网补全**，你同意后才会联网（可跳过）。

如果下载包未经 Apple 公证，macOS 可能提示无法验证开发者。请只从本项目 GitHub Releases 下载；确认来源后，可在 Finder 中右键应用选择「打开」，或到「系统设置 → 隐私与安全性」允许打开。正式 Release 应使用 Developer ID 签名并公证。

**卸载**：退出 LaunchBloom，把 `发射台.app` 拖到废纸篓；如需清除数据，删除 `~/Library/Application Support/LaunchBloom/`。

## 使用提示

| 操作 | 方式 |
|---|---|
| 唤出面板 | 按住 Shift + 鼠标移到左上角；或点 Dock 图标；或 ⌘⌥L |
| 关闭面板 | Esc、切到其他 App、点关闭按钮 / ⌘W |
| 看应用是干什么的 | 鼠标悬停图标，气泡显示名称 + 用途 |
| 启动应用 | 单击分组内图标，或分组卡片底部的小图标 |
| 移动应用到别的分组 | 右键应用 → 移到分组 |
| 改应用用途 | 右键应用 → 编辑用途 |
| 调整分组顺序 | 点顶栏「⇅ 调整分组」后拖动文件夹卡片 |
| 浏览图标多的分组 | 鼠标放到文件夹卡片上端，图标走马灯滚动；移到图标上即停 |
| 隐藏私密应用 | 连点顶部 logo 4 次解锁隐藏分组；解锁后单击 logo 立即隐藏 |

若左上角与系统触发角冲突，请在「系统设置 → 桌面与程序坞 → 触发角」把左上角设为「无」，或在 LaunchBloom 设置里改到其他角落。

## 一句话介绍（社交平台 / Release 页可直接复制）

macOS Tahoe 移除了 Launchpad，我干脆自己做了一个更懂我的版本。

发射台 LaunchBloom 会自动整理你 Mac 上的全部应用：每个 App 标注用途、按场景分组、按使用频次变色。忘了某个 App 是干什么的？看一眼就知道。忘了它叫什么？按用途搜。想启动？触发角或 ⌘⌥L 瞬间唤出，一点即发。

App 太多记不住？发射台帮你想起来。

## 隐私与联网

- 应用清单、分组、使用频次和设置只保存在本机 `~/Library/Application Support/LaunchBloom/`。
- 本地服务只监听 `127.0.0.1`，并使用随机令牌、Host/Origin 校验防止其他网页调用。
- 点击「检查更新」会访问 GitHub Releases。
- 联网补全描述**必须经过你同意**：首次启动会弹窗询问（拒绝则不再询问），手动点「刷新应用」也会联网。补全会把缺少用途说明的应用名称发送给 Homebrew、Apple Mac App Store 查询、GitHub Search，并可能访问查询结果中的应用官网，以生成一句话用途。轻量自动刷新不联网。可以在设置中关闭描述补全。补全失败或离线不会留下记录，下次启动还会再次询问。
- LaunchBloom 不包含遥测或分析 SDK。

## 数据来源

分类与用途来自内置的 `catalog.json`（约 200 个主流 macOS 应用 + 关键词规则），本地离线匹配。未收录的应用会联网补全（Homebrew / Mac App Store / GitHub / 官网），也可以右键手动编辑用途，手写内容优先级最高。首次安装没有历史使用记录，初始标记统一为「少用」，之后按真实启动变化。

## 支持作者

如果这个项目帮到了你，请在 GitHub 上点 Star，也欢迎打赏：

- [爱发电打赏](https://ifdian.net/a/infni)（支持支付宝 / 微信）
- 微信扫码直接打赏，金额随喜：

<p align="center"><img src="assets/wxpay_qr.png" width="220" alt="微信打赏二维码"></p>

## 开发者构建

```bash
./build_release.sh
```

默认生成 universal2 的 `dist/LaunchBloom-<版本>.zip` 和 SHA-256 校验文件，并使用 ad-hoc 签名。发布者应在构建时设置仓库地址，否则应用内检查更新会被禁用：

```bash
LAUNCHBLOOM_REPO=https://github.com/<owner>/<repo> ./build_release.sh
```

正式分发建议设置 Developer ID 和公证凭据：

```bash
LAUNCHBLOOM_REPO=https://github.com/<owner>/<repo> \
DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
NOTARY_PROFILE=<notarytool-keychain-profile> \
./build_release.sh
```

## 许可

MIT。见 [LICENSE](LICENSE)。
