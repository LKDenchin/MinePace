# MinePace 跨平台启动

解压后进入 MinePace 目录。需要 Python 3.10 或更新版本、Node.js 22 或更新版本（含 npm）。启动本地世界还需要 Java 8。首次启动需要联网获取锁定的 npm 依赖及 Mojang 服务端。模型需要相应的 API 凭据。

## Linux / macOS

```bash
read -rs MINEPACE_API_KEY
export MINEPACE_API_KEY
python3 portable.py --local --accept-eula --goal diamond
```

输入 API 密钥后按回车。使用本地模式前阅读 Minecraft EULA（https://www.minecraft.net/eula）。脚本下载并校验 Minecraft Java 1.16.5 服务端，启动独立世界，等待服务端就绪后自动接入智能体。默认使用 DeepSeek Flash。要换目标，将 diamond 换为 chest 或 inventory:torch:8。通过 --seed 更换种子，通过 --calls 30 限制调用次数。

Windows 使用同一 Python 入口，改用 python，并在 PowerShell 中通过安全方式设置当前进程的 MINEPACE_API_KEY。

## 接入已有 Minecraft 服务端

```bash
python3 portable.py --host 127.0.0.1 --port 25565 --goal chest
```

游戏客户端采用离线身份连接。请使用你控制的、允许离线身份接入的 Minecraft Java 1.16.5 测试服。已有服务端模式可自行传入 --viewer 和 --viewer-port，默认在终端和 JSON 日志中查看进度。自定义兼容接口使用 --model 和 --base-url。

每次本地启动创建独立世界。进度和最终报告默认在 runs 目录中，启动本地服务端时另有 server.log。结束后会请求服务端保存并退出。

