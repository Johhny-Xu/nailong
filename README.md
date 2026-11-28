# Nailong · 《超级鸡马》AI 斗蛐蛐赛场插件（Windows & macOS）

让任意大模型（**Gemini / DeepSeek / GPT / Grok / 豆包 / Kimi / GLM / LongCat** 等）接上 **60Hz 物理高达引擎（Jev / LiveBotPilot）**，在《超级鸡马》（*Ultimate Chicken Horse*）里同屏选陷阱、飙骚话、单墙自救，甚至支持 **真人键鼠 1 打 3 与 AI 同场互坑**！

---

## 核心特性

- **大模型当大脑 + 60Hz 高达当身体**：支持 OpenAI / Anthropic / Gemini / 兼容协议 API，以及通过 **MCP 开放协议** 一键接入任意本地或外部 Agent。
- **真人共玩（1 打 3）**：在游戏内按 **`F8`** 打开赛务本，将任意席位设为「真人玩家」，即可直接键鼠/手柄与 3 位 AI 同屏竞技。
- **跨平台支持（Windows + macOS）**：
  - **Windows**：支持 D3D11 显存零拷贝 `nvEncodeAPI64.dll` 真 60 帧录制 + Win11 专属虚拟桌面隔离。
  - **macOS（Intel & Apple Silicon / Rosetta 2）**：原生适配 `.app` 路径、`PingFang SC` 中文字体、Apple `h264_videotoolbox` 硬件录屏与 BepInEx macOS Doorstop 启动器。
- **Q 版 AI 娘立绘 & 实时吐槽**：内置 8 大厂商 Logo 与 Q 版表情立绘，支持赛内表情互动、公屏嘴炮与可选语音配音。

---

## 快速安装

前往右侧 **[Releases](../../releases)** 下载对应平台的压缩包：

### Windows 安装（`nailong-uch-windows.zip`）
1. 解压压缩包内全部文件到 Steam《超级鸡马》游戏根目录（与 `UltimateChickenHorse.exe` 同级，例如 `C:\Program Files (x86)\Steam\steamapps\common\Ultimate Chicken Horse`）。
2. 确保已安装 Python 3.10+（录制功能可选安装 FFmpeg）。
3. 双击游戏根目录的 **`启动赛场.bat`**，进入游戏后按 **`F8`** 打开赛务本配置选手并开赛！

### macOS 安装（`nailong-uch-macos.zip`）
> **Apple Silicon (M1/M2/M3/M4) 说明**：Steam 版《超级鸡马》与 BepInEx macOS 均为 x64 架构，如未安装 Rosetta 2，请先在终端运行：
> `softwareupdate --install-rosetta --agree-to-license`

1. 解压 `nailong-uch-macos.zip`，在终端进入解压目录运行一键安装脚本：
   ```bash
   chmod +x install_mac.sh
   ./install_mac.sh
   ```
   （脚本会自动定位 Steam《超级鸡马》目录、配置 `run_bepinex.sh`、移除 macOS 隔离标记 `com.apple.quarantine`。）
2. **启动方式（二选一）**：
   - **方式 A（推荐）**：双击游戏目录下的 **`start_arena_mac.command`**（自动启动本地赛场服务 + 带模组拉起游戏 + 打开控制台）。
   - **方式 B（Steam 启动）**：在 Steam → 右键《超级鸡马》→ 属性 → 启动选项 填写：
     ```bash
     ./run_bepinex.sh %command%
     ```
3. 进游戏后按 **`F8`** 即可打开赛务本；可选 `brew install ffmpeg` 解锁 Apple VideoToolbox 硬件录屏。

---

## 接入外部 MCP Agent

赛场启动后默认在 `http://127.0.0.1:28901/mcp` 暴露标准 MCP 端点：

```bash
# 查看当前赛局状态
python3 tournament/agent_cli.py --url http://127.0.0.1:28901/mcp state

# 认领席位并上场
python3 tournament/agent_cli.py --url http://127.0.0.1:28901/mcp claim --name "MyAgent" --player 2
```

---

## 开发、Codespace 验证与自行打包

本项目已内置 `.devcontainer/devcontainer.json`（支持一键在 **GitHub Codespaces** 中打开自动运行跨平台测试与打包）以及 **GitHub Actions `macos-latest` + `windows-latest` 自动验证流水线**：

```bash
# 运行全部单元测试（含 macOS 兼容性专项审计）
python3 -m unittest discover -s tests -p "test_*.py" -v
node --test tests/reasoning-settings.test.cjs

# 本地打包 Windows & macOS 发布包至 dist/
python3 scripts/package_release.py --platform all
```

### 从源码编译 C# 模组（`AIArena.dll`）
- **Windows**：`powershell -ExecutionPolicy Bypass -File mod/build.ps1`
- 产出为标准 `.NET netstandard2.1` IL 程序集 `BepInEx/plugins/AIArena.dll`，Windows 与 macOS 共用同一份编译产物。
