# AirDrop Plus · Linux（TUI）

iPhone ↔ Linux 之间传文件 / 剪贴板，复用 AirDrop Plus 的 HTTP 协议与 iOS 快捷指令，
把 Windows 托盘外壳换成终端界面。**上游 `server.py`、`mdns.py`、API 协议一行未改**，
所以手机端快捷指令不需要任何修改。

## 与 Windows 版的差异

| 能力 | Windows | Linux（本分支） |
|---|---|---|
| 界面 | pystray 托盘 + Tk 设置窗 | Textual TUI + 可选托盘（无设置窗，`s` 弹窗设置） |
| 通知 | windows_toasts | D-Bus 桌面通知 → notify-send → 纯事件流，三级降级 |
| 通知按钮 | 支持 | 支持（`打开文件夹`），点击回调走 `ActionInvoked` |
| 通知中心常驻 | 无 | `--pin-notification` 留一条不消失的条目 |
| 传输进度 | 无 | 双向进度条（`↑` 上传 / `↓` 下载） |
| 剪贴板 | Win32 API | wl-clipboard（Wayland）/ xclip（X11），带活性探测 |
| 开机自启 | HKCU Run | XDG autostart（默认）或 systemd --user（`--install-service`） |
| 防火墙/提权 | netsh + UAC | 不需要（ufw 未启用时无需任何配置） |
| 单实例 | 扫进程名 | `flock`（进程退出自动释放，异常退出不留锁） |
| 默认保存目录 | `%USERPROFILE%\Downloads` | XDG 下载目录（中文桌面自动识别 `~/下载`） |

## 安装

```bash
# 1) 剪贴板系统包（必需，否则剪贴板方向不可用）
sudo apt install wl-clipboard        # Wayland（GNOME/KDE 默认）
sudo apt install xclip               # 纯 X11 会话才需要

# 2) Python 依赖
#    --system-site-packages 是为了让托盘能用系统自带的 gi/AppIndicator，
#    不加也能跑，只是 --tray 会降级成通知中心条目。
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements-linux.txt
```

> 不要用根目录的 `requirements.txt`——那是 Windows 打包用的，含 `pywin32`、`win10toast` 等无法在 Linux 安装的包。

## 运行

三种形态，同一套服务内核、同一个实例锁，同一时间只能跑一个：

| 命令 | 形态 | 适用 |
|---|---|---|
| `python -m linux` | TUI 终端界面 | 平时用这个：状态、双向进度、事件、设置 |
| `python -m linux --tray` | 托盘常驻 | 不想占终端；托盘不可用时自动降级为下一行 |
| `python -m linux --headless` | 无界面常驻 | 开机自启 / systemd |

```bash
python -m linux --status          # JSON 运行状态
python -m linux --stop            # 结束正在运行的实例
```

常用参数（临时生效，不写配置）：

| 参数 | 说明 |
|---|---|
| `--port 53843` | 临时换端口（须与快捷指令一致） |
| `--key 123456` | 临时换密钥（须与快捷指令一致） |
| `--save-path ~/下载` | 临时换保存目录（不存在会自动创建） |
| `--ip 192.168.9.106` | 多网卡时强制用于广播的 IP |
| `--no-notify` | 只留终端事件，不弹系统通知 |
| `--pin-notification` | 在通知中心留一条常驻条目（TUI/headless 都可加） |

## 接 iPhone

1. 装快捷指令：https://www.icloud.com/shortcuts/87c14547b1de4195b903ce1d18495c2f
2. 在快捷指令里把 **设备码** 填成 TUI 顶部显示的 6 位码（例如 `k2mavz`）
3. 地址两种都行：
   - `http://k2mavz.local:53843` —— 依赖 mDNS，路由器开了 AP 隔离会失败
   - `http://192.168.9.106:53843` —— TUI 里显示的裸 IP，最稳
4. 端口、密钥要与 `config/config.ini` 一致（默认 `53843` / `123456`，**建议改掉密钥**）

## TUI 快捷键

| 键 | 作用 |
|---|---|
| `q` | 退出（会注销 mDNS 广播） |
| `r` | 立即重新广播 mDNS，并重探剪贴板 |
| `o` | 打开保存目录 |
| `c` | 复制访问地址到剪贴板 |
| `s` | 设置（密钥 / 端口 / 保存目录 / 开机自启） |
| `i` | 在多网卡间切换广播 IP（VPN、Tailscale 场景） |
| `n` | 临时开关桌面通知 |

传输区同时显示两个方向：`↓` 电脑→手机（手机在下载）、`↑` 手机→电脑（手机在上传）。

## 托盘 / 通知中心

`--tray` 注册一个 StatusNotifierItem 托盘图标，菜单里有：状态行、打开保存目录、复制访问地址、桌面通知开关、退出。

- **GNOME 需要扩展**：`gnome-extensions enable ubuntu-appindicators@ubuntu.com`（Ubuntu 一般已预装，启用后注销重登）
- 托盘不可用时会**自动降级**：打印原因 → 转成无界面常驻 + 通知中心常驻条目，功能不丢
- 无论走 TUI 还是托盘，都可以加 `--pin-notification`，在通知中心留一条**不自动消失**的条目（带「打开文件夹」按钮）

```bash
python -m linux --tray                  # 托盘（推荐，不占终端）
python -m linux --tray --pin-notification
```

## 开机自启 / systemd 常驻

两套后端，TUI 设置里的开关默认写 **XDG autostart**（由桌面会话拉起）：

```bash
# 等价于写入 ~/.config/autostart/airdrop-plus.desktop
# TUI 里按 s，打开「开机自启」即可
```

需要崩溃自动拉起、日志进 journald 时，改用 systemd --user：

```bash
python -m linux --install-service     # 写单元 + enable + 立即启动
python -m linux --service-status      # {"available":true,"installed":true,"active":true,...}
python -m linux --uninstall-service   # 停止并移除
journalctl --user -u airdrop-plus -f  # 看日志
```

> ⚠️ **systemd 单元跑在图形会话之外**：Wayland 的剪贴板需要会话内的 seat，
> 所以 systemd 模式下剪贴板会显示「不可用」（程序会自己探测并说明原因）。
> 收文件、发文件、通知、mDNS 都正常。要剪贴板就用 XDG autostart 或手动开 TUI。

## 通知

三级降级，任意一级可用就工作，**都不可用时不影响传输**：

1. **D-Bus**（`org.freedesktop.Notifications`，经 jeepney）：原生横幅、图片预览、`打开文件夹` 按钮、同事件就地替换
2. **notify-send**：无按钮，TUI 里 `n` 或 `--no-notify` 可关
3. **纯事件流**：SSH / systemd 等没有桌面会话时，只写 TUI 与日志

注意：系统「免打扰 / 专注模式」会压掉横幅，这是系统级开关，程序无法绕过。
托盘模式的托盘图标本身就是常驻入口，不需要 `--pin-notification`。

## 排错

| 现象 | 原因 / 处理 |
|---|---|
| `mDNS 重试中` | `.local` 名称被占用（上次异常退出的残留记录或另一个实例）。会自动退避重试，通常 1~2 分钟恢复；期间用裸 IP 访问 |
| 手机连不上 | 先确认同一 Wi-Fi、路由器没开 AP 隔离；用 `http://<IP>:53843/device/info` 自测 |
| `密钥错误` | 快捷指令里的密钥与 `config.ini` 的 `key` 不一致 |
| `版本不匹配` | 快捷指令要求的 `ShortcutVersion` 高于 `config.ini` 的 `version`（当前 1.7） |
| 剪贴板不可用 | 三种原因：缺 `wl-clipboard`/`xclip`；进程不在图形会话内（systemd 服务、SSH）；选区被卡死的客户端占住（重启会话可恢复）。TUI 会直接显示具体原因 |
| 托盘图标不出现 | `gnome-extensions enable ubuntu-appindicators@ubuntu.com` 后注销重登；`--tray` 会打印检测结果 |
| 已在运行 | `python -m linux --stop` 先停掉后台实例，或 `--status` 看 pid |
| 通知不弹 | `--no-notify` 是否开着；`n` 键是否关了；系统免打扰；SSH 会话没有 D-Bus |

## 代码结构

```
linux/
├── __main__.py         入口：参数解析、单实例、TUI/tray/headless 分流
├── runtime.py          HTTP 服务 + mDNS 广播 + 网络变化恢复
├── server_linux.py     server.py 子类，双向传输进度（100ms 节流）
├── clipboard_linux.py  wl-clipboard / xclip（带活性探测与缓存）
├── notifier_linux.py   D-Bus → notify-send → 事件流；通知中心常驻条目
├── tray.py             StatusNotifierItem 托盘（pystray），不可用时自动降级
├── systemd_linux.py    systemd --user 单元的安装/状态/卸载
├── startup_linux.py    自启门面：XDG autostart 或 systemd
├── single_instance.py  flock
├── events.py           进程内事件总线
├── paths.py            XDG 路径、下载目录探测
└── tui.py              Textual 界面
```

平台分叉只发生在四个门面文件里，Windows 分支保留原实现：

```
clipboard.py   → clipboard_win.py   / linux/clipboard_linux.py
notifier.py    → notifier_win.py    / linux/notifier_linux.py
startup.py     → startup_win.py     / linux/startup_linux.py
firewall.py    → win_elevate.py     / 空实现
```

## 性能取舍

- 剪贴板、通知都是**按需调用**，空闲时零轮询、零 CPU
- 双向进度都按 100ms 节流：100MB 文件只产生约 20 次 UI 更新，而不是每 512KB 一次
- UI 每 250ms 批量消费事件，状态字符串不变就不重绘
- 剪贴板活性探测结果缓存 30s，TUI 每 250ms 查一次也不会产生系统调用
- 事件环形缓冲 500 条，长时间运行不会涨内存
- 单实例用 `flock`，不扫进程表；`is_image_file` 只读 16 字节文件头
- 所有外部命令（wl-copy、notify-send、systemctl）都有超时，任何一环卡死都不会拖住 Flask 请求线程
