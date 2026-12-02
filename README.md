# MoeTransfer（V1.0.0）

同一个 WiFi 下，手机和电脑之间传文件、传笔记。不用登录，不需要服务器，数据不出局域网。

## 这是什么

两台设备各跑一个进程，进程自带一个 HTTP 服务和一套页面。打开页面就能看到同网段的其他设备，选中一台，把文件或笔记发过去。

- 手机装 APK，电脑跑桌面版；不想装 App 也行，手机浏览器直接打开电脑窗口标题里的地址就能用
- 收到的文件直接落在「下载/MoeTransfer」这类用户能找到的位置，并按类型分好类
- 设置里能看版本、跳作者主页和项目主页，还能一键检查更新
- 笔记里可以直接贴图、拖图，图片跟着笔记一起发过去，接收端直接能看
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

窗口标题会显示 `MoeTransfer · 192.168.x.x:8787`，那个地址就是手机要访问的地址。

**手机**

装 APK（构建方式见下），或者直接在手机浏览器里打开上面那个地址。

**传东西**

1. 两端连同一个 WiFi
2. 左侧「附近设备」会自动列出扫描到的机器；列不出来就在下面手动填 `192.168.1.9:8787`
3. 点一下设备选中它
4. 文件页把文件拖进虚线框（或点「选择文件」），笔记页写一条点「保存到本机」
5. 在列表里点「发送」，对端就收到了

文件会先存到本机，再点发送才推给对方。这样断网了也不会丢已经传过来的东西。

## 文件存在哪

收到的文件直接落在用户能找到的地方，不再先塞进应用私有目录再让你「下载」一次——安卓上那等于占两份空间，而且高版本 Android 的应用私有目录用文件管理器根本进不去。

默认位置：

| 平台 | 位置 |
|---|---|
| Windows / macOS / Linux | `~/Downloads/MoeTransfer` |
| 安卓 | 存储根下的 `MoeTransfer`（`/storage/emulated/0/MoeTransfer`） |

进去之后按类型分了子目录，不会所有东西糊在一起：

```
图片/  视频/  音频/  文档/  压缩包/  程序/  其他/
```

这七个目录在启动时就建好了，不是收到文件才出现——打开目录就能看到结构，知道东西会被放到哪。

同名文件不会被覆盖，自动变成 `截图 (1).png`、`截图 (2).png`。

位置可以在设置里改：直接把路径填进输入框即可；右边的「...」会在文件管理器里打开当前目录，方便确认。安卓上「...」是灰的——系统没有从应用跳转到任意目录的通用入口。

数据库文件是另一回事，它一直在应用自己的位置：开发态是项目下的 `data/`，打包后 Windows 是 `%APPDATA%\MoeTransfer\data\`。

## 笔记

条数没有限制，都进本地 SQLite，关掉应用再开还在。

列表按更新时间倒序，每条显示标题（没填标题就取正文首行）、正文前 200 字、时间和来源。**点一下列表项的正文区域**会弹出全文——段落换行原样保留，正文长就滚动，旁边的图片可以点开放大。弹窗里能直接发送或转去编辑。

条目上的三个按钮：发送（推到选中的设备）、编辑（内容回填到上方编辑器）、删除（连图片一起删）。

笔记里可以插图：点「加图片」、`Ctrl+V` 粘贴截图、或把图片拖进编辑器。图片单独落盘，笔记只存引用；发到别的设备时会先推图片、再用对端分配的 id 重写引用。

## 设备名

默认取操作系统的主机名，后面加个设备类型，比如 `Ritax-电脑`、`MI-14-手机`。主机名改了，名字会在下次启动时跟着变。

如果在设置里手动改过名字，就以你填的为准，不再跟随主机名——不然改个名下次启动又被覆盖回去。两台机器重名时可以在设置里改一下区分。

## 传输是怎么实现的

- **发现**：UDP 广播到 8788 端口，在线的实例回一个包，带上自己的名字、平台和 HTTP 端口。广播同时发 `255.255.255.255` 和子网定向广播（如 `192.168.1.255`），家用路由器通常只放行其中一种。
- **服务**：每台设备起一个 HTTP 服务，默认 8787，被占用会自动往后找五个端口。前端页面也由这个服务伺服，所以桌面窗口、手机 App、手机浏览器加载的是同一份页面、调同一套接口，不存在两套逻辑。
- **文件**：发送时由本机服务端流式推给对端，256KB 一块，不经过浏览器内存——再大的文件也不会把手机的内存撑爆。对端边收边写盘边算 sha256，中途断了会删掉半截文件，不留脏数据。
- **笔记**：同一个 id 比较 `updated_at`，旧副本不会覆盖新内容，两端各改一次也不会互相冲掉。
- **笔记里的图片**：图片走和文件一样的落盘流程，只是它会记在笔记的 `images` 字段里。发送时先把图片推给对端，拿到对端分配的 id 再改写引用——两边的文件 id 不一样，不重写的话对方收到的是个指向空文件的链接。
- **配对码**：设置里可以填。留空表示不校验，适合自己家的网络；填了之后其他设备必须带同样的码才能发送或下载。本机自己的界面不受这个限制——下载用的是普通链接，没法附加自定义请求头。

## 目录

```
backend/features/transfer/
    store.py        SQLite + 文件落盘
    server.py       HTTP 接口 + 页面伺服
    discovery.py    UDP 广播发现
    sender.py       把本机的东西推给对端
frontend/
    index.html  css/app.css  js/app.js      纯原生，没有构建步骤
backend/platforms/                          窗口、托盘、防火墙、打包适配
tests/                                      接口测试与双端联调测试
```

## 打包

三个平台的构建方式不一样，谁都不轻松。仓库里带了 GitHub Actions 配置（`.github/workflows/build.yml`），推 tag 或者手动触发就会把三个产物都打出来，挂到 Release 上。

产物文件名带版本号，版本从 `backend/config.py` 的 `APP_VERSION` 取（`scripts/get_version.py` 负责读）：

```
MoeTransfer-1.0.0-windows-x64.exe
MoeTransfer-1.0.0-linux-x64.tar.gz
MoeTransfer-1.0.0-android-arm64-v8a.apk
```

本地打完想改名的话，跑一下 `python scripts/get_version.py` 拿到版本号再拼。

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

```bash
sudo apt install -y openjdk-17-jdk autoconf libtool pkg-config zlib1g-dev \
    libncurses5-dev libncursesw5-dev cmake libffi-dev libssl-dev
pip install buildozer cython==0.29.36
cp scripts/config/buildozer.spec .
buildozer android debug
# 产物：bin/*.apk
```

首次构建要下载 Android SDK 和 NDK（约 3-5GB），半小时起步。之后有缓存会快很多。

> **当前状态：跑不通。** `buildozer.spec` 里写着 `android.add_jars = lib/pywebview-android.jar`，
> 但仓库里没有这个文件。它是 pywebview 的 `interop/android` Gradle 工程编译出来的产物，
> 上游也不提交二进制。两条补法：
>
> 1. 在有 Android SDK 的环境里编译一次：
>    `git clone https://github.com/r0x0r/pywebview && cd pywebview/interop/android && ./gradlew :lib:assembleRelease`，
>    把产出重命名成 `lib/pywebview-android.jar`
> 2. 把 `interop/android/lib/src/main/java/com/pywebview/` 下的 Java 源码 vendor 进仓库，
>    改用 `android.add_src` 让 p4a 直接编译（spec 里第 188 行有注释掉的写法）
>
> 在此之前，CI 里安卓那个 job 标了 `continue-on-error`，不影响 Windows / Linux 出包。

### 为什么不建议本地 Docker

Docker 能跑通这三件事，但没什么优势：镜像里同样要装一遍 SDK/NDK，体积和耗时都省不下来，Windows 上还得依赖 WSL2。CI 的 runner 本身就是干净的 Linux，有缓存，还能直接把产物挂到 Release。

Docker 真正合适的场景是你有台 Linux 服务器想复用。参考命令：

```bash
docker run --rm -v "$PWD":/app -w /app kivy/buildozer buildozer android debug
docker run --rm -v "$PWD":/app -w /app python:3.12-bookworm \
  bash -c "apt-get update && apt-get install -y libgtk-3-0 libwebkit2gtk-4.0-37 \
  libgirepository1.0-dev libcairo2-dev pkg-config && \
  pip install -r requirements.txt && pyinstaller MoeTransfer.spec --noconfirm"
```

## 已知问题

- 只在局域网内工作。要跨网络就得有中继服务器，这一版没做。
- 没有断点续传。大文件传到一半断了只能重发。
- 图片按原图传输，不做压缩。手机相册里的原图动辄几 MB，一次贴十几张会比较慢。
- 部分企业 WiFi 开了 AP 隔离（设备之间不能直接通信），广播收不到，只能手动填地址；这种情况下填了也未必通。
- 安卓端我没法在真机上验证，只跑过接口测试和页面渲染。有异常请带上机型和 Android 版本提 issue。

## 许可

GPLv3，见 [LICENSE](LICENSE)。前身项目也是 GPLv3。
