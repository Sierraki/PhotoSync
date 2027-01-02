<p align="center">
  <img src="image/README/1775990295672.png" alt="PhotoSync 图标" width="100">
</p>

<h1 align="center">PhotoSync</h1>

<p align="center">
  <strong>把 Android 手机里的照片和视频同步到 Windows 电脑。</strong><br>
  支持 Wi-Fi 和 USB，电脑端可选桌面版或网页版。
</p>

<p align="center">
  <a href="https://github.com/Sierraki/PhotoSync/releases/latest"><b>下载 PhotoSync</b></a>
  ·
  <a href="#开始同步">使用说明</a>
  ·
  <a href="https://github.com/Sierraki/PhotoSync/issues">问题反馈</a>
</p>

<p align="center">
  <a href="https://github.com/Sierraki/PhotoSync/releases"><img src="https://img.shields.io/github/downloads/Sierraki/PhotoSync/total?label=%E4%B8%8B%E8%BD%BD%E9%87%8F" alt="GitHub Release 附件累计下载量"></a>
  <a href="https://github.com/Sierraki/PhotoSync/commits/main/"><img src="https://img.shields.io/github/last-commit/Sierraki/PhotoSync/main?display_timestamp=committer&amp;label=%E6%9C%80%E5%90%8E%E6%9B%B4%E6%96%B0" alt="最后更新"></a>
  <a href="https://github.com/Sierraki/PhotoSync/stargazers"><img src="https://img.shields.io/github/stars/Sierraki/PhotoSync?style=flat&amp;label=Stars" alt="GitHub Star 数"></a>
  <a href="#下载与启动"><img src="https://img.shields.io/badge/Windows-x64-0078d4" alt="支持 Windows x64"></a>
  <a href="#下载与启动"><img src="https://img.shields.io/badge/Android-8.0%2B-3ddc84" alt="支持 Android 8.0 及以上"></a>
  <a href="https://github.com/Sierraki/PhotoSync/blob/main/LICENSE.md"><img src="https://img.shields.io/badge/license-EULA-64748b" alt="用户许可协议"></a>
</p>

<div align="center">

## 下载与启动

| 版本 | 直接下载 | 怎么用 |
| --- | --- | --- |
| **Windows&nbsp;网&#8288;页&#8288;端** | [PhotoSync-Windows-Web-x64.exe](https://github.com/Sierraki/PhotoSync/releases/latest/download/PhotoSync-Windows-Web-x64.exe) | 双击启动本地服务，在默认浏览器使用。保持控制台窗口打开，输入 `quit` 可退出。 |
| **Windows&nbsp;桌&#8288;面&#8288;端** | [PhotoSync-Windows-Desktop-x64.exe](https://github.com/Sierraki/PhotoSync/releases/latest/download/PhotoSync-Windows-Desktop-x64.exe) | 双击在独立窗口使用。需要 Microsoft Edge WebView2 运行时。 |
| **Android&nbsp;手&#8288;机&#8288;端** | [PhotoSync-Android.apk](https://github.com/Sierraki/PhotoSync/releases/latest/download/PhotoSync-Android.apk) | Android 8.0 或更高版本可安装。目前提供调试签名试用版。 |

</div>

上表直接下载最新版。发布页的附件会标明各端版本号。手机安装 APK，电脑从网页版和桌面版中任选一个。两个 Windows 版本共用同一套界面和同步服务。Wi-Fi 同步无需配置 ADB。 [查看发布记录](https://github.com/Sierraki/PhotoSync/releases)

## 主要功能

- 手机 App 支持扫码连接，也可以手动输入电脑地址。
- 支持增量同步和全量同步。日常备份可用增量同步，想重新检查手机相册时可用全量同步。
- 电脑端可以查看同步进度、日志、已传输文件和跳过的重复文件。

## 开始同步

先启动电脑端，在 **应用设置** 中选择并保存 **照片存储路径**，再按所用的连接方式操作。

### Wi-Fi 局域网

1. 把手机和电脑连接到同一个可信的局域网。
2. 在手机 App 中扫描电脑端 **连接手机** 区域的二维码，或手动输入该区域显示的地址。
3. 在手机端点击 **测试连接**。连接成功后，选择 **增量同步** 或 **全量同步**。

### USB 有线连接

USB 同步使用 Android SDK Platform-Tools 中的 ADB。

- **Windows 网页端**需要自行下载并解压 Platform-Tools，再在 **应用设置 → ADB 路径** 中选择包含 `adb.exe` 的文件夹。 [下载 Platform-Tools](https://developer.android.com/tools/releases/platform-tools)
- **Windows 桌面端**内置固定版本的 Platform-Tools（36.0.2）。桌面端优先使用你设置的外部 ADB。未设置外部路径、路径无效或在指定位置找不到 `adb.exe` 时，会自动使用内置 ADB。

仓库源码不包含 Platform-Tools。自行构建桌面版时，安装 Platform-Tools 并在设置中指定 `adb.exe` 路径，或将 `adb.exe` 所在目录加入系统 PATH。已发布的桌面安装包仍包含内置版本。

1. 在 Android 手机上开启 **USB 调试**，用支持数据传输的 USB 线连接电脑，并在手机上允许该电脑调试。
2. 在电脑端选 **有线 ADB**。如果连接了多台设备，从 **USB 设备** 列表选择这次要同步的手机。
3. 连接成功后，选择 **增量同步** 或 **全量同步**。

如果 USB 连接仍然失败，可以下载新版 Platform-Tools，解压后在 **应用设置 → ADB 路径** 中选择新版 `adb.exe` 所在的文件夹，保存后刷新设备。 [下载最新版 Platform-Tools](https://developer.android.com/tools/releases/platform-tools)

## 更新下载包

用 `packing/` 里的脚本打包，成品文件名会带上版本号。每个目录保留一个待发布包，提交并推送到 `main`。只更新其中一个包时，另外两个沿用各自目录里的文件。

- Android 手机端在 `release/Android/`，例如 `PhotoSync-Android-2.0.apk`
- Windows 桌面端在 `release/Desktop/`，例如 `PhotoSync-Windows-Desktop-x64-1.0.0.exe`
- Windows 网页端在 `release/Web/`，例如 `PhotoSync-Windows-Web-x64-1.0.0.exe`

GitHub Actions 会把三个文件发布到一个新的 Release，并上传固定名称的副本供 README 的最新版链接使用。下载量徽章统计 Release 附件累计下载次数。只更新源码时，下载包继续沿用上次发布的版本。

## 问题反馈

反馈时请附上 Android 版本、Windows 版本、PhotoSync 版本，以及使用的电脑端入口和连接方式。如果能复现问题，也请附上操作步骤和相关日志。提交前可遮盖本机路径和照片文件名。 [提交 Issue](https://github.com/Sierraki/PhotoSync/issues)

PhotoSync 由 Sierraki 创建。
