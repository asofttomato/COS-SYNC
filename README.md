# COS-SYNC

Windows x64 / Linux amd64 桌面客户端，使用 Rclone Bisync 在本地文件夹和腾讯云 COS 之间双向同步。支持系统托盘、定时任务、首次合并冲突选择、批量删除保护。Windows 支持签名更新，Linux 使用系统软件包。

## 下载与安装

在仓库的 **Releases** 页面打开最新版本，选择适合的附件。

| 系统 | 安装包 | 首次安装或升级 |
| --- | --- | --- |
| Windows x64 | COS-SYNC-3.1.0-Windows-x64-Setup.exe | 运行单文件安装器，确认检测到的旧版本或选择安装位置 |
| Debian / Ubuntu amd64 | COS-SYNC-3.1.0-Linux-amd64.deb | sudo apt install ./COS-SYNC-3.1.0-Linux-amd64.deb |

Windows 安装器可识别注册的客户端，也会尝试通过原自启动、计划任务和常用位置寻找 Windows 2.1.0 / 3.0.0。未注册的自定义旧目录可浏览选择原位置。安装内容经过签名验证；首次安装和升级使用同一个 Setup.exe。

Linux 通过 apt 判断已安装的软件包版本，已有 Linux 3.0.0 的配置会在 3.1.0 首次启动时原地迁移。如果旧版为未打包的 Linux 2.1.0，自动迁移尚未验证。

下载后可使用 Windows PowerShell Get-FileHash 或 Linux sha256sum 校验发布页提供的 SHA-256。GitHub 自动生成的 Source code 压缩包只包含源代码。

## 卸载

- Windows 在“设置 → 应用 → 已安装的应用”中选择 COS-SYNC 卸载，也可运行安装目录下的 COS-Uninstall.exe。
- Linux 在软件中心卸载，或运行 sudo apt remove cos-sync。

卸载前等待同步完成并退出托盘。卸载移除程序和系统级集成，保留本地及云端同步文件、用户配置、历史、日志和恢复副本。重新安装时可复用保留的配置。Linux 的用户级偏好仍可保存在用户目录中。

## 使用

1. 首次安装时，在“同步设置”保存数据目录，再配置桶名、地域、远端子目录及凭据。原地升级时先检查继承的目录和连接。
2. 首次安装或从 2.1.0 升级后默认为暂停。核对位置无误后恢复同步，手动执行一次。
3. 首次合并会保留两端独有文件。遇到同路径不同内容时，先核对清单，再选择以本地或云端为最新，也可以暂不合并。已有完整比对记录的升级继续按历史增量同步。
4. 在“用量与记录”和“运行日志”查看任务结果。在“风险与解锁”审核高风险操作。解锁前先核实所有设备均已停止同步。
5. 硬盘迁移前先等待同步结束并暂停任务。支持系统托盘的桌面环境中，关闭窗口后程序仍驻留托盘。退出托盘不会自动禁用计划任务。

**删除会双向传播。** 风险检测和有限的恢复副本无法替代独立备份。请先用独立测试目录与存储桶验证。具体操作与已知限制见 [升级说明](升级说明.txt)。

## 源码与构建

- `desktop/` 包含 Windows WPF 客户端、托盘和进程通信。
- `desktop/linux/` 包含 Linux Qt 客户端，使用相同的私有 JSON 进程通信协议。
- `core/` 包含 Python 同步引擎、状态存储、风险检查、调度及迁移逻辑。
- `setup/` 包含安装助手和签名验证公钥。
- `tests/` 是离线测试，使用临时数据和本地模拟云端。

### Windows

需要 Windows x64、.NET Framework 4.8 和 PowerShell 7。测试所需的 `runtime/` 不存放在 Git 中。可从已验证的安装目录 `Releases/3.0.0/runtime` 复制到仓库根目录，包含 Python 3.13.17 嵌入式运行时和 Rclone 1.76.0。

```powershell
New-Item -ItemType Directory -Force work | Out-Null
.\runtime\python\python.exe -X utf8 tests\test_release.py
.\build.ps1
```

`build.ps1` 仅编译客户端。正式单文件安装器 `work/dist/COS-SYNC-3.1.0-Windows-x64-Setup.exe` 通过 `package.ps1` 构建，需要可运行 python 的 Python 环境（安装 cryptography 库）及与公钥匹配的加密发布私钥。3.1.0 起使用可跨机器备份的 RSA-3072 密钥，后续发布保持一致。

### Linux

支持带 systemd 用户会话的 Debian / Ubuntu amd64 桌面系统。需要 Python 3.11+、Rclone 1.76.0、Qt for Python（PySide6 Essentials 6.8.3）、`findmnt` 和 `xdg-open`。定时及登录同步由 systemd 用户单元执行，托盘自启动由 XDG Autostart 执行。程序配置和历史存储在 `$XDG_DATA_HOME/cos-sync`（默认 `~/.local/share/cos-sync`），首次启动默认为暂停。

Linux 新安装使用自身的配置和同步历史，现有 Windows 2.1.0 原地迁移流程仅适用于 Windows。Linux 通过发行包管理器安装或升级。

构建和离线测试：

```bash
# 从 Rclone 官方发布页下载并校验 Linux amd64 1.76.0，将 rclone 和 README.txt 解压至 runtime/linux/。
mkdir -p runtime/linux work
python3 -m venv work/linux-venv
work/linux-venv/bin/python -m pip install PySide6-Essentials==6.8.3
PYTHONPATH=core work/linux-venv/bin/python -m unittest discover -s tests
work/linux-venv/bin/python package-linux.py
```

`package-linux.py` 生成 `work/dist/COS-SYNC-3.1.0-Linux-amd64.deb`，包含 Linux Rclone、Qt 客户端及共享核心。Windows 对应的 WPF 程序和安装/升级助手由 `package.ps1` 单独构建；Linux 交叉构建可使用 `setup/package_windows_cross.py`，需提供 Mono、.NET Framework 4.8 引用程序集及经过验证的 Windows runtime。

**NTFS 文件名兼容：** Linux 的 NTFS 同步目录挂载启用 `windows_names` 时，会为 Rclone 使用 `--local-encoding Slash,Dot,Colon`，使云端半角冒号 `:` 对应本地全角冒号 `：`。其他 Linux 文件系统使用 Rclone 默认编码。启用该编码时，同步根目录和配置目录本身的路径不能包含冒号或编码转义符，目录内的文件和子目录支持映射。改变已初始化目录的编码设置会触发历史校验保护，禁止自动重同步或传播误删。

### Windows / Linux 双系统共享 NTFS

只有同时具备共享功能的 Windows、Linux 客户端才可以交替运行。操作系统应完全关机后再切换，Linux 需要以可读写方式挂载同一 NTFS 卷，并启用 `windows_names`。

1. 在原来管理该目录的客户端，暂停同步，等当前任务完成。
2. 在“同步设置”勾选“双系统共用同一 NTFS 同步目录”，保存原目录和原云端位置，恢复同步并手动执行一次。原来已完成的独立历史会迁移，继续增量同步。
3. 切换另一个系统，选中同一物理 NTFS 目录，勾选共享模式，并配置同一 COS 桶、地域和子目录。
4. 恢复同步。共享模式统一使用 Windows 的 Rclone 文件名编码，包括冒号映射。系统切换后的删除需要核对并确认，增改仍按既有历史计算。
5. 如果发现历史校验失败、上一次任务未完成、两端提交记录不一致或大小写路径冲突，则停止同步。请检查对应系统的 Cache 工作清单、日志、恢复副本及两端文件。禁止删除历史或标记来绕过拦截。

共享状态保存在同步目录的 `.cos-sync-state/history.json`，归属标记为 `.cos-sync-owner`；这些控制文件不会同步为用户数据。云端 `.cosserver-control` 仅保存提交校验记录与锁。两个平台的历史由同一卷及 NTFS 目录记录号绑定，分别验证客户端设备；每次成功同步后提交新的共同历史。进入写入阶段的中断会冻结历史，旧历史回退也会被云端提交记录识别。共享模式固定使用 Rclone 1.76.0 的历史格式。同步目录及程序数据目录的根路径须采用普通 Windows 兼容名称。

Windows 2.1.0 / 3.0.0 可通过 3.1.0 安装器原地迁移，两个系统均须运行具备共享功能的新版本。

## 更新记录

详见 [CHANGELOG.md](CHANGELOG.md)。3.1.0 更新签名密钥已轮换，Windows 3.0.0 用户请下载新的完整 Setup.exe 升级。以后发布需要保留并使用同一把加密私钥；私钥在忽略的 publisher 目录，不进入仓库。

## 隐私与凭据

密钥保存在本机的 `Config/rclone.conf` 中，属于明文配置。Linux 的配置目录仅允许当前用户访问。请限制本地访问权限，仅授予同步所需的 COS 权限。不要上传配置、缓存、日志、密钥、真实同步文件或未经脱敏的错误截图。
