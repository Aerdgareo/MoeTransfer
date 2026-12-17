# MoeTransfer（V1.1.4）

同一个 WiFi 下，设备之间互传文件、传笔记。不用登录，不需要服务器，数据不出局域网。
手机↔电脑、手机↔手机、电脑↔电脑都可以——每台装了应用（或打开页面）的设备既是发送端也是接收端。

## 这是什么

每台设备各跑一个进程，进程自带一个 HTTP 服务和一套页面。打开页面就能看到同网段的其他设备，选中一台，把文件或笔记发过去。

- 手机装 APK、电脑跑桌面版；不想装 App 也行，手机浏览器直接打开电脑窗口标题里的地址就能用
- 手机之间、电脑之间同样能互传：两台手机都装 APK（连着同一 WiFi），在「附近设备」里互相选中即可
- 页面分三个标签页：**笔记**、**文件**（本机选的文件）、**接收**（别的设备发来的文件），收发分开不混
- 收到的文件落在「下载/MoeTransfer」这样的位置，并按「收到的文件 / 本机的文件」再按类型分好类
- 收到文件或笔记会提醒：页面内弹提示条并自动刷新列表；安卓弹系统通知，电脑有托盘时弹托盘气泡
- 笔记支持贴图、拖图、粘贴截图；图片可以点开放大，也可以在应用内**编辑**（画笔、橡皮、旋转翻转、撤销重做）；支持一键把所有笔记**导出成 zip**（每条一个 txt，图片在 zip 的 `images/` 里）
- 文件可以「打开」「所在目录」「下载」；安卓端统一走系统自带的打开方式选择器
- 安卓端支持从系统相册、文件管理器、浏览器等其他应用「分享」文件或文本到 MoeTransfer，导入后直接转发给其他设备
- 笔记、文件都能「发送」到选中的设备，包括「笔记里的图片」
- 全程走局域网，没有云端、没有账号、没有流量限制

## 来历

MoeTransfer 起源于一个待办应用 TodoList。那套代码里最难的部分——pywebview 窗口、安卓打包链路、托盘、防火墙规则、存储路径——是现成的，而待办功能本身已经有更成熟的工具。所以这里换了个方向，把「跨设备传东西」单独做成应用，只保留平台壳和 SQLite 存储，业务层全部重写。

版本从 V1.0.0 开始算。旧应用的代码在另一个仓库的历史里，与本仓库无关。

## 用法

**电脑**

```bash
pip install -r requirements.txt
python main.py
```

窗口标题会显示 `MoeTransfer · 192.168.x.x:18887`，那个地址就是其他设备可以访问的地址。

**手机**

装 APK（构建方式见下），或者直接在手机浏览器里打开上面那个地址。

**传东西**

1. 两端连同一个 WiFi（手机开热点、另一台设备连上热点也可以）
2. 左侧「附近设备」会自动列出扫描到的机器；列不出来就点顶栏的刷新图标重新扫描，或在下面手动填 `192.168.1.9:18887`
3. 点一下设备选中它
4. 「文件」页点「选择文件」（电脑上也可以把文件拖进虚线框），「笔记」页写一条点「保存到本机」
5. 在列表里点「发送」，对端就收到了，收到的文件会出现在对端的「接收」页

文件会先存到本机，再点发送才推给对方。这样断网了也不会丢已经传过来的东西。

**两个小技巧**

- 手机和手机互传：两台手机都打开应用并连同一 WiFi，各自会出现在对方的「附近设备」里（名字相同可以在设置里改设备名区分）。
- 电脑和电脑互传：两台电脑都开着程序即可，操作与手机互传完全一样。

## 文件存在哪

默认位置：

| 平台 | 位置 |
|---|---|
| Windows / macOS / Linux | `~/Downloads/MoeTransfer` |
| 安卓 | 存储根下的 `MoeTransfer`（`/storage/emulated/0/MoeTransfer`） |

目录是两级结构，先分「收到的文件 / 本机的文件」，再按类型分：

```
MoeTransfer/
├─ 收到的文件/   图片/ 视频/ 音频/ 文档/ 压缩包/ 程序/ 其他/
└─ 本机的文件/   图片/ 视频/ 音频/ 文档/ 压缩包/ 程序/ 其他/
```

这些目录在启动时就建好了，打开「打开储存目录」就能看到结构。同名文件不会被覆盖，自动变成 `截图 (1).png`。

位置可以在设置里改：

- 「选择目录」打开应用内目录浏览，逐级进入、返回上级、跳常见位置；弹窗里还能**新建文件夹**
- 「打开目录」在电脑上打开系统文件管理器；在安卓上直接抛出系统原生的打开方式（可选系统文件管理或其他文件管理器），系统里没有合适的应用时退回应用内浏览
- 文件页、接收页的「打开储存目录」做同样的事

安卓 11 及以上系统的「分区存储」会限制直接写入共享存储里的普通目录。应用启动时会请求**所有文件访问权限**（在跳出的系统设置页里打开 MoeTransfer 的「允许访问所有文件」开关）；如果保存时提示「没有写入权限」，去系统设置里把这个开关打开即可。

> 安卓 10 及以上，点「打开」文件时，应用会把文件复制一份到系统媒体库的 `MoeTransfer` 目录（图片进 `Pictures/MoeTransfer/`，视频 `Movies/MoeTransfer/`，音频 `Music/MoeTransfer/`，其他进 `Download/MoeTransfer/`），再把这份副本交给系统打开方式——这是为了绕开 Android 13/14 对跨应用 URI 授权的限制。原文件仍留在储存目录里，副本可在系统图库 / 文件管理里看到。

数据库文件（笔记、文件记录、设置）一直在应用自己的数据目录：开发态是项目下的 `data/`，打包后 Windows 是 `%APPDATA%\MoeTransfer\data\`，安卓是应用私有目录。

运行日志（`backend.log`，单文件 10MB 轮转、保留 5 份）不放在 exe 旁边：开发态在项目根 `logs/`，打包后 Windows 在 `%APPDATA%\MoeTransfer\logs\`，Linux 在 `~/.moetransfer/logs/`，macOS 在 `~/Library/Logs/MoeTransfer/`，安卓在应用私有目录的 `logs/`。

## 笔记

条数没有限制，存在应用数据目录的 SQLite 数据库（`transfer.db`）里，关掉应用再开还在。**笔记不在储存目录里**，要带走请用「导出笔记（zip）」。

列表按更新时间倒序，每条显示标题（没填标题就取正文首行）、正文前 200 字、时间和来源。**点一下列表项的正文区域**会弹出全文——段落换行原样保留，正文长就滚动，图片可以点开放大。弹窗里能直接发送或转去编辑。

条目上的三个按钮：发送（推到选中的设备）、编辑（内容回填到上方编辑器）、删除（连图片一起删）。

笔记里可以插图：点「加图片」、`Ctrl+V` 粘贴截图、或把图片拖进编辑器。图片单独落盘，笔记只存引用；发到别的设备时会先推图片、再用对端分配的 id 重写引用。**笔记图片不会出现在「文件 / 接收」列表里**，只跟着笔记走（历史版本遗留的笔记图片在启动时会自动标记隐藏）。

**图片编辑**：在笔记编辑器的缩略图上点「编辑」打开编辑弹窗，可以：

- 用**画笔**涂画，选颜色、调粗细；用**橡皮**擦掉画过的标注（只擦标注，底图不受影响）
- **撤销 / 重做**任意一步操作，「清空标注」一次去掉所有笔画
- 旋转（左右 90°）、水平 / 垂直翻转；旋转或翻转后，已画的标注会跟着画面一起变换
- 保存后生成一张新图替换笔记里原来的图片

**导出笔记（zip）**：笔记页列表下方的「导出笔记（zip）」会下载一个压缩包，里面：

```
001-笔记标题.txt
002-另一条.txt
images/照片.jpg
images/截图.png
```

每个 txt 里写着标题、时间、来源、正文，并列出它引用的图片路径；所有笔记引用的图片都在 `images/` 下（重名会自动加序号）。

## 接收与通知

- 收到文件或笔记时，当前页面底部会弹一条提示（如「收到文件：报告.pdf（来自 某某手机）」），并自动刷新对应列表
- 安卓端同时发一条**系统通知**（通知栏「收到文件 / 收到笔记」）；Android 13 及以上首次启动会请求通知权限，需要允许后才会显示
- 电脑端在窗口最小化到托盘时，通过托盘气泡提示
- 「接收」页带刷新图标按钮，列表不会自动更新的情况下可以手动刷新

## 从其他应用分享到 MoeTransfer（安卓）

在系统相册里选中照片 → 分享 → 选择 MoeTransfer（文件管理器、浏览器等应用的分享面板同理）：

- 分享的图片 / 文件会导入到「文件」页的「本机的文件」，页面自动切过去并提示导入数量，选中目标设备后点发送即可
- 只分享文本（如浏览器分享网页文字）时，会保存成一条笔记并自动切到「笔记」页
- 应用已经开着时再次分享也能收到：不会重新启动应用，后台服务和设备选择状态都保留

实现上是在 Android 清单里为入口 Activity 声明了 `ACTION_SEND` / `ACTION_SEND_MULTIPLE`（任意 MIME 类型）的 intent-filter，并设置 `launchMode=singleTask`，由 `android_share.py` 读取启动 Intent 和 `onNewIntent` 的内容。

## 打开文件与目录

文件列表每一项都有「打开」「发送」「所在目录」「下载」「删除」：

- **打开**：电脑用系统默认程序；安卓把系统原生的「打开方式」选择器弹出来（Android 10+ 先导出到系统媒体库副本，Android 9 及以下用文档 URI）。历史上落在应用私有目录里的旧文件同样可以打开
- **所在目录**：电脑在文件管理器里定位到文件；安卓打开所在目录，落在应用私有目录里的历史文件则退回应用内浏览
- **下载**：把文件另存一份到系统的下载目录（`Download/MoeTransfer/`）；网页内不支持直接下载链接，所以统一由后端复制

## 设备名

默认取操作系统的主机名，后面加个设备类型，比如 `Ritax-电脑`、`MI-14-手机`。主机名改了，名字会在下次启动时跟着变。

如果在设置里手动改过名字，就以你填的为准，不再跟随主机名。两台机器重名时可以在设置里改一下区分。

## 传输是怎么实现的

- **发现**：UDP 广播到 8788 端口，在线的实例回一个包，带上自己的名字、平台和 HTTP 端口。广播同时发 `255.255.255.255` 和各网卡的真实子网广播（按掩码算，家用 /24、热点 /24、校园 /17 都适用）；同时在后台每 3 秒广播一次 announce，就算某次探活丢包，几秒内也能互相看到。每次扫描都会重新计算广播地址，切换 WiFi / 开热点后不需要重启。
- **服务**：每台设备起一个 HTTP 服务，默认 **18887**，被占用会自动往后找五个端口。前端页面也由这个服务伺服，所以桌面窗口、手机 App、手机浏览器加载的是同一份页面、调同一套接口，不存在两套逻辑。
- **防火墙**：Windows 上首次启动会检查防火墙规则——如果系统为旧版本 exe 生成过阻止规则（你在弹窗里点过「取消/阻止」就会产生，Block 优先于 Allow，表现为同 WiFi 却互相找不到），会弹一次 UAC 清理它，并按端口放行 TCP 18887 与 UDP 8788。这一步在后台线程进行，不会卡住窗口启动。
- **文件**：发送时由本机服务端流式推给对端，256KB 一块，不经过浏览器内存——再大的文件也不会把手机的内存撑爆。对端边收边写盘边算 sha256，中途断了会删掉半截文件，不留脏数据。
- **笔记**：同一个 id 比较 `updated_at`，旧副本不会覆盖新内容，两端各改一次也不会互相冲掉。
- **笔记里的图片**：图片走和文件一样的落盘流程，只是会以 `role=note` 入库，不进入文件列表；发送时先把图片推给对端（同样带 `role=note`），拿到对端分配的 id 再改写引用——两边的文件 id 不一样，不重写的话对方收到的是个指向空文件的链接。
- **通知**：服务端维护一个带递增序号的事件队列，前端每 2 秒轮询 `/api/notifications?since=…` 拿新事件；系统通知由服务端直接调平台接口（安卓 NotificationManager、桌面托盘）。
- **配对码**：设置里可以填。留空表示不校验，适合自己家的网络；填了之后其他设备必须带同样的码才能发送或下载。本机自己的界面不受这个限制——下载用的是普通链接，没法附加自定义请求头。

## 目录

```
backend/features/transfer/
    store.py            SQLite + 文件落盘（含笔记图片 role 隔离）
    server.py           HTTP 接口 + 页面伺服
    discovery.py        UDP 广播发现
    sender.py           把本机的东西推给对端
    notifications.py    接收事件队列 + 系统通知
frontend/
    index.html  css/app.css  js/app.js      纯原生，没有构建步骤
backend/platforms/                          窗口、托盘、防火墙、打包适配
    impl/mobile/android_openers.py          安卓系统打开方式（MediaStore / 文档 URI）
    impl/mobile/android_notifications.py    安卓系统通知
tests/                                      接口测试与双端联调测试
```

## 打包

三个平台的构建方式不一样，谁都不轻松。仓库里带了 GitHub Actions 配置（`.github/workflows/build.yml`），推 tag 或者手动触发就会把三个产物都打出来，挂到 Release 上；Release 说明自动取自 `CHANGELOG.md` 当前版本那一节。

产物文件名带版本号，版本从 `backend/config.py` 的 `APP_VERSION` 取（`scripts/get_version.py` 负责读）：

```
MoeTransfer-1.1.4-windows-x64.exe
MoeTransfer-1.1.4-linux-x64.tar.gz
MoeTransfer-1.1.4-android-arm64-v8a.apk
```

本地打完想改名的话，跑一下 `python scripts/get_version.py` 拿到版本号再拼。安卓的 `versionName` 取自 `scripts/config/buildozer.spec` 的 `version`，发版时两处要一起改。

### Windows

```bash
pip install -r requirements.txt
pyinstaller MoeTransfer.spec --noconfirm
# 产物：dist/MoeTransfer.exe（单文件，约 26MB）
```

### Linux

必须在 Linux 上打，PyInstaller 不做交叉编译：

```bash
sudo apt install -y libgtk-3-0 libwebkit2gtk-4.0-37 gir1.2-webkit2-4.0 \
    libgirepository1.0-dev libcairo2-dev pkg-config
pip install -r requirements.txt
pyinstaller MoeTransfer.spec --noconfirm
tar -C dist -czf MoeTransfer-linux-x64.tar.gz MoeTransfer
```

`build.py` 里还有打成 AppImage 的完整流程，需要额外装 appimagetool。

### Android

需要 Linux + JDK 17 + Android SDK。**构建前要多做一步**：编译 pywebview 的 Android 桥。

```bash
# 系统依赖
sudo apt install -y openjdk-17-jdk autoconf libtool pkg-config zlib1g-dev \
    libncurses5-dev libncursesw5-dev cmake libffi-dev libssl-dev
pip install buildozer cython==0.29.36

# SDK：用 sdkmanager 装好 platforms;android-33 和 build-tools，然后
export ANDROID_HOME=/path/to/android-sdk

# 1. 编译 pywebview 桥 → lib/pywebview-android.jar
scripts/build_android_bridge.sh

# 2. 打 APK
cp scripts/config/buildozer.spec .
buildozer android debug
# 产物：bin/*.apk
```

`lib/pywebview-android.jar` 是 `buildozer.spec` 要求的依赖，但上游 pywebview 不提交这个二进制。桥本身只有 7 个 Java 文件、零外部依赖，源码 vendor 在 `android-bridge/`，用 `javac` 对着 `android.jar` 直接编，不需要拉 Gradle。

首次构建要下载 NDK 和编译 Python（约 3-5GB），CI 上实测 12 分钟。之后有缓存会快很多。

CI 里这一整条链路已经跑通（`.github/workflows/build.yml`），踩过的坑都写在步骤注释里。

### 图标与启动页

- `app_icon.png`：应用图标（512×512），Android 图标源 / Linux 图标
- `app_icon.ico`：Windows 图标（多尺寸）
- `presplash.jpg`：安卓启动页（1080 宽，p4a 用 `FIT_CENTER` 完整显示不裁切）
- `frontend/assets/splash.jpg`：桌面加载页显示的启动图

### 为什么不建议本地 Docker

Docker 能跑通这三件事，但没什么优势：镜像里同样要装一遍 SDK/NDK，体积和耗时都省不下来，Windows 上还得依赖 WSL2。CI 的 runner 本身就是干净的 Linux，有缓存，还能直接把产物挂到 Release。

## 已知问题

- 只在局域网内工作。要跨网络就得有中继服务器，这一版没做。
- 没有断点续传。大文件传到一半断了只能重发。
- 图片按原图传输，不做压缩。手机相册里的原图动辄几 MB，一次贴十几张会比较慢。
- 部分企业 WiFi 开了 AP 隔离（设备之间不能直接通信），广播收不到，只能手动填地址；这种情况下填了也未必通。
- 安卓端「打开文件」会在系统媒体库的 `MoeTransfer` 目录留下一份副本（见「文件存在哪」），不会自动清理。
- 安卓 13/14 上部分厂商 ROM 可能仍会拦截或简化系统打开方式选择器；如果点「打开」没有反应，可在系统设置里检查默认打开方式。

## 许可

GPLv3，见 [LICENSE](LICENSE)。前身项目也是 GPLv3。
