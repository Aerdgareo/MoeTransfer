# 更新记录

## V1.0.7 · MoeTransfer

- **安卓「选择文件」二次修复**：V1.0.6 把 JNI 操作移到 UI 线程后，真机又暴露
  `Intent.createChooser(intent, '选择文件')` 的第二参数是 `CharSequence`，pyjnius
  不把 Python str 转过去，报 `No static methods called createChooser matching
  your arguments`。改为直接用 `ACTION_GET_CONTENT` 拉起——它本身就会弹出应用选择
  列表，系统文件管理器和第三方文件管理器都可选，且完全绕开 chooser 的重载问题。
  选中的 `content://` 仍走 ContentResolver 复制到缓存后入库。

## V1.0.6 · MoeTransfer

- **电脑版服务起不来的根因修复**：默认 HTTP 端口 8787 在部分 Windows 上落在
  系统保留端口段（如 Hyper-V/WSL 保留的 8714-8813），`bind()` 抛
  `WinError 10013`；原本「被占用就往后试 5 个」的容错全部落在同一保留段内而失效。
  表现为窗口能显示加载页、但保存笔记/发送/选文件全部连不上后端。默认端口改为
  18887（保留段之外）。发现端口是 UDP 且未在保留段，保持不变。
- **安卓「选择文件」报错修复**：`pick_files()` 在 HTTP 服务线程里 import
  `android.activity` 并 `bind(on_activity_result=...)`，该模块加载时会创建引用
  `PythonActivity$ActivityResultListener` 的 Java 代理；子线程 JNIEnv 没 attach 到
  app ClassLoader，报 `ClassNotFoundException`。现在把 import / bind / autoclass /
  startActivityForResult 全部放到 UI 线程，HTTP 线程只等待结果。

## V1.0.5 · MoeTransfer

- **APK 覆盖安装（真正修复）**：V1.0.3 尝试把固定 debug key 复制到
  `$HOME/.android/`，但 buildozer 沙箱不认这个路径，实测 v1.0.1 / v1.0.3 /
  v1.0.4 三个包的签名指纹各不相同，升级仍需卸载。现在构建完成后用
  `apksigner` 对产物显式重签成仓库固定 key（指纹 `922e757a…`），从本版起版本间
  可直接覆盖安装。注意：V1.0.4 及更早版本用的是临时 key，首次升级到 V1.0.5
  仍需卸载一次旧版。

## V1.0.4 · MoeTransfer

- **修复安卓文件选择器**：真机上 `from jnius import jarray` 导入失败（当前
  pyjnius 不导出它），点「选择文件」只弹「当前环境缺少 jnius」。改为用
  `autoclass('[Landroid/content/Intent;')` / `autoclass('[B')` 创建 Java 数组，
  并把底层异常文本带进提示，便于定位。

## V1.0.3 · MoeTransfer

- **检查更新地址**：之前是拿 `github.com` 直接替换成 `api.github.com`，少了
  `/repos/`，所以真机上一直报「还没发布过版本」。现在拼成
  `https://api.github.com/repos/<owner>/<repo>/releases/latest`。
- **APK 可覆盖安装（首次尝试，未生效）**：CI 每次用 runner 临时生成的 debug
  keystore，版本之间签名不一致。当时把固定 key 复制到 `$HOME/.android/` 试图
  解决，但 buildozer 沙箱不认该路径，实际无效；真正的修复在 V1.0.5。

## V1.0.2 · MoeTransfer

- **安卓选文件可用第三方文件管理器**：`ACTION_OPEN_DOCUMENT`（SAF）与
  `ACTION_GET_CONTENT` 一起放进 chooser。前者覆盖系统文档与云盘，后者覆盖只实现
  了自己的文件选择器、不响应 SAF 的第三方文件管理 app；选中的 `content://` 一样
  复制到缓存后入库。

## V1.0.1 · MoeTransfer

真机（Android 9 / WebView 79）实测后的修复：

- **弹窗遮罩**：CSS `inset: 0` 简写在 WebView 79 上不被识别，笔记全文、设置、
  图片查看器的遮罩缩在左上角。改成 `top/right/bottom/left` 四边显式定位。
- **安卓收件目录**：buildozer 只在 manifest 里声明存储权限，不会自动弹运行时
  授权。首次安装因此静默退回应用私有目录；现在启动前主动申请，授权后自动把
  回退的设置改回 `/storage/emulated/0/MoeTransfer`。
- **检查更新**：Android 上 Python 找不到 CA 证书，报 `CERTIFICATE_VERIFY_FAILED`。
  改用打包自带的 certifi 构造 TLS 上下文，并把证书错误翻译成可读提示。
- **安卓选文件**：系统 WebView 没实现 `onShowFileChooser`，「选择文件」点了没
  反应。新增 `/api/pick-file`，走 SAF（`ACTION_OPEN_DOCUMENT`）选文件、复制到
  缓存后直接入库；不需要存储权限。

## V1.0.0 · MoeTransfer

MoeTransfer 的第一个版本。

### 和待办应用的关系

它脱胎于 TodoList 那套代码，但业务层是重写的：任务、子任务、周期任务、分类、标签、日历、时间轴、统计、WebDAV 同步、附件管理、Excel 导出、桌面任务提醒，这一整套都删掉了，代码量从 149 个文件降到 60 个左右。留下的是平台壳——pywebview 窗口、安卓打包、托盘、防火墙、存储路径——以及 SQLite 这一层。

这样做省掉的正是最难写的部分，而换来的是一款只有一个目标的工具。

### 新增的传输能力

**设备发现**：UDP 广播到 8788，在线实例回包带上名字、平台和 HTTP 端口。同时发受限广播和子网定向广播，因为不少路由器只放行其中一种。探活窗口 1.5 秒。

**HTTP 服务**：每台设备起一个，默认 8787，被占用时自动往后试五个端口。它同时承担三件事——伺服前端页面、读写本机数据、接收其他设备推送。因此桌面窗口、手机 App、手机浏览器加载的是同一份页面，调同一套接口。

这样做带来的直接好处是：不再需要 pywebview 的 JS 桥接层。上一版的 `bridge.js`、能力矩阵、`get_platform_info` 那一套平台适配全部删掉了，桌面和安卓走完全相同的代码路径。

**文件传输**：发送时由本机服务端流式推给对端，256KB 一块，不经过浏览器。上一版是把整个数据集序列化成 JSON、附件转 base64 塞进去，10MB 就顶天了；现在没有这个限制。对端边收边写盘边算 sha256，中途失败会删掉半截文件。

**笔记**：SQLite 存储，同 id 按 `updated_at` 后写覆盖，旧副本不会冲掉新内容。

**笔记详情**：列表原来只给 200 字预览，想看全文只能点「编辑」——那是编辑态，不是阅读态，长笔记没法读。现在点列表项的正文区域会弹出全文，保留换行、正文可滚动、图片可放大，弹窗里能直接发送或转去编辑。

**笔记里的图片**：编辑器可以加图片、直接粘贴截图、把图片拖进来。图片单独落盘，笔记只记引用。跨设备发送时先把图片推过去，用对端返回的新 id 重写引用——两边的文件 id 必然不同，不重写的话对方拿到的笔记会指向不存在的文件。这一条有测试覆盖。

**配对码**：可在设置里填。留空不校验；填了之后其他设备必须带同样的码。本机界面从 127.0.0.1 进来时不受限制——下载走普通链接，加不了自定义请求头，这个口子必须留。

**关于与更新**：设置面板底部显示版本号、作者主页、项目主页，以及「检查更新」按钮。更新检查打 GitHub 的 `releases/latest`，比版本号判断有没有新版，有就给下载链接。网络不通、被限流、还没发过版本都翻译成人话，不弹红框。链接一律走系统浏览器，且只允许 GitHub 域名——这个接口能拉起浏览器，白名单外的直接拒绝。

**CI 实测结果**：三平台全部通过并挂到 Release。Windows 约 1 分钟、Linux 约 1 分 15 秒、Android 约 12 分钟（其中 p4a 编译占 9 分钟）。

安卓这条链路是接手时就断的，打通花了 19 轮。按遇到顺序：
- `buildozer.spec` 里留着原作者机器的绝对路径 `/home/codeworker/...`，换机器必失败；`p4a.source_dir` 指向 p4a 自己的克隆目录，属循环依赖
- 命令写成 `yes | buildozer ... | tail`，退出码变成 `tail` 的 0，失败也绿灯
- 缺 `lib/pywebview-android.jar`：它是 pywebview 的 Gradle 工程产物，上游不提交二进制。桥只有 7 个 Java 文件、import 全是 `android.*`，于是把源码 vendor 到 `android-bridge/`，用 `javac --release 8` 对着 `android.jar` 直接编，不值得为它拉整套 AGP
- `android.add_src` 在当前 p4a 里是死代码（只解析不消费），spec 里注释掉的写法是旧时代遗留
- `icon.filename` 是 `.ico`，buildozer 只认 PNG
- buildozer 找 sdkmanager 只认 `$sdk/tools/bin/` 旧布局，补一条到 `cmdline-tools/latest` 的目录软链接
- 接管外部 SDK 时预检查 build-tools 目录，得预先装好
- runner 默认 `JAVA_HOME` 指向 JDK 11，sdkmanager 要求 17，要写进 `GITHUB_ENV`
- 缺 `extra_manifest_application_arguments.xml`（内容就一行 `usesCleartextTraffic="true"`，但没有它 WebView 打不开 `http://127.0.0.1`）
- `presplash.filename` 指向 `todo_presplash.png`，这文件在旧仓库里也从没存在过

调试手段：job 日志要 token 才能读，于是在失败分支里发 `::error::` 注解，用公开 API `check-runs/{id}/annotations` 读。buildozer 失败时输出是「报错 → 几十行环境变量转储 → 页脚」，且每行带 ANSI 颜色码；注解要先剥颜色码、再以转储起点为锚点取前面的内容，否则抓到的全是噪音。

**产物带版本号**：`MoeTransfer-1.0.0-windows-x64.exe` 这种命名。版本单一来源是 `backend/config.py`，由 `scripts/get_version.py` 读出，CI 三个平台都调它，不在别处再写一遍正则。

**手动添加设备**：企业 WiFi 开了 AP 隔离时广播收不到，侧栏可以填 `IP:端口` 直接加。加入前会先请求一次 `/api/info` 确认对面是谁。

**收件目录**：收到的文件不再塞进应用私有目录，而是直接落到用户能找到的地方，并按类型分子目录（图片 / 视频 / 音频 / 文档 / 压缩包 / 程序 / 其他）。默认位置：桌面是 `~/Downloads/MoeTransfer`，安卓是存储根下的 `MoeTransfer`。文件名按传输时的原名保存，只处理三类真会出问题的情况：Windows 不允许的字符换成下划线、首尾的点和空格去掉、超长截断（保留扩展名）。隐藏文件的前导点保留——`.env` 不该被改成 `env`。七个分类目录启动时就建好，不是收到文件才创建——否则用户打开目录看不到「视频」之类的空文件夹，会以为分类没生效。视频格式补上了国内常见的 `.rmvb`、`.mpg`、`.m2ts` 等。同名文件自动加序号，不覆盖。

之所以这么改：安卓上「先存应用私有目录再让用户下载」等于占两份空间，而且高版本 Android 的私有目录用文件管理器进不去，用户根本拿不到文件。

位置可在设置里改，输入框直接填路径；右边「...」在文件管理器里打开当前目录。安卓上该按钮不可用——系统没有从应用跳转到任意目录的通用入口。

**顺便记一笔**：一开始「...」做的是原生目录选择框（Windows 走 SHBrowseForFolder，mac 走 osascript，Linux 走 zenity）。实测在 HTTP 工作线程里会阻塞，点了要点两次才有反应，还偶发 501。既然输入框已经能改路径，选择框就删掉了，省一处不稳定。

**设备名**：默认取主机名加设备类型后缀。用户没手动改过时，每次启动按当前主机名重算，改了电脑名能跟着变；一旦在设置里改过就固定住，不再被覆盖。

### 平台层的调整

- 托盘图标缺失时不再导致应用起不来，降级为无托盘模式运行。之前图标文件不存在会直接 `sys.exit(1)`，是个真 bug。
- 托盘不再启动任务提醒服务，图标和菜单文案改成「互传」。
- 平台接口里的任务提醒、日历相关方法保留签名，实现改成空函数，避免动接口影响四个平台实现。
- 补了应用图标（`app_icon.ico` 及源文件 `assets/icon-source.png`），之前仓库里根本没有这个文件。

### 测试

- `tests/test_transfer_server.py`：笔记读写、时间戳冲突、文件上传下载逐字节比对、sha256、配对码校验、删除、静态页面伺服与路径穿越防护。
- `tests/test_transfer_send.py`：同进程内起两套服务模拟 A→B，验证文件 200KB 逐字节一致、来源标记、配对码拦截、目标不可达时的报错文案；另有一条带图笔记的用例，确认图片会先过去并且对端拿到的是重新分配的 id。

### 验证情况

桌面端在真实 WebView2 窗口里跑通过：服务启动、页面渲染、笔记与文件列表、下载、跨实例发送（截图与接口响应均已确认）。

安卓端没有真机可测，只验证了接口与页面渲染，以及打包配置的修改。

---
