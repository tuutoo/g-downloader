# 抖音无水印原画质下载器 (`g-downloader`)

零第三方依赖（纯 Python 标准库），支持 **Docker 部署**、**本地网页版** 与 **命令行 CLI**。自动解析抖音分享文案中的视频与图文链接，并发探测最高原画质无水印流（4K / 2K / 1080P），支持 **双保存模式**：

1. **存到服务器目录（默认 `downloads/`）**：适合本机或 Docker / NAS 挂载卷持久化保存，自动按 `作者_标题` 命名、记录历史并支持 `ffprobe` 画质实测校验。
2. **直接下载到本地设备（浏览器弹出下载框）**：无需占用服务器磁盘，直接流式透传原画 MP4（图文作品自动打包为 `.zip`）到当前浏览器的手机或电脑本地；也可随时将服务器已存历史记录下载到本地设备。

---

## 快速部署：Docker（推荐）

### 方式一：使用 GitHub Container Registry 预构建镜像（支持 `amd64` / `arm64`）

```bash
docker run -d \
  --name g-downloader \
  -p 8765:8765 \
  -v $(pwd)/downloads:/app/downloads \
  --restart unless-stopped \
  ghcr.io/tuutoo/g-downloader:latest
```

启动后在电脑或手机浏览器访问 `http://<你的服务器IP>:8765` 即可使用。

### 方式二：使用 Docker Compose

```bash
docker compose up -d
```

如需本地源码重新构建镜像：

```bash
docker compose up -d --build
```

### 环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `HOST` | `127.0.0.1`（Docker 内为 `0.0.0.0`） | 服务监听地址 |
| `PORT` | `8765` | 服务监听端口 |
| `DOWNLOAD_DIR` | `./downloads`（Docker 内为 `/app/downloads`） | 服务器内置下载保存目录 |
| `NO_BROWSER` | `0`（Docker 内为 `1`） | 设为 `1` 时启动不自动打开浏览器 |

---

## 本地直接运行（Python 3.10+）

### 1. 本地网页版

Windows 可直接双击 [start_web.bat](start_web.bat)，或运行：

```powershell
python main.py
```

### 2. 命令行模式

- **直接下载分享文案**：
  ```powershell
  python main.py "5.84 复制打开抖音，看看【Muse的作品】... https://v.douyin.com/V8FmwWwS1Cg/"
  ```
- **交互粘贴模式**：
  ```powershell
  python main.py -i
  ```
- **从文本文件批量下载**：
  ```powershell
  python main.py -f links.txt
  ```
- **仅解析查看画质与直链信息**：
  ```powershell
  python main.py --info "https://v.douyin.com/V8FmwWwS1Cg/"
  ```
