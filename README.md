# Jellyfin 智能跳片 · MoviePilot V3

首版 0.1.0。读取视频章节，或比较同季不同集重复出现的音频，在媒体旁生成 Jellyfin EDL 读取插件使用的文件。默认只预览。不会重封装视频，也不会直接操作 Jellyfin 数据库。

## 安装与试用

1. 在 MoviePilot V3 插件市场添加仓库 `https://github.com/FH-C/Jellyfin-AutoSkip`。也可以用宿主的 `PLUGIN_LOCAL_REPO_PATHS` 指向本仓库根目录。确认 MoviePilot 容器内能运行 `ffmpeg`、`ffprobe`，V3 依赖清单声明了 NumPy。
2. 启用插件，在媒体根目录中填写 **MoviePilot 容器里** 的绝对路径。先选一季，例如 `/media/tv/示例剧/Season 01`。保留「仅预览」，勾选立即扫描，保存。详情页显示上一次扫描统计与最近 80 项结果。
3. 核对时间，关闭预览，再勾选立即扫描。目录需允许 MoviePilot 写入。已有 EDL 以及用户改过的 EDL 会保留。多个扩展名共用同一个文件名时只能使用一份 EDL。
4. Jellyfin 后台的插件仓库添加 [EdlToMediaSegments 清单（英文）](https://raw.githubusercontent.com/vtrunner/EdlToMediaSegments/refs/heads/main/manifest.json)，安装该插件并重启。12.4 请先确认后台显示兼容版本。两个容器都要能读取同一目录中的媒体与 EDL。
5. Jellyfin 后台运行「媒体片段扫描」，后续也可等 Jellyfin 定时扫描。客户端播放设置中为片头和片尾选择提示或自动跳过。不同客户端的支持程度不同。参考 [Jellyfin 媒体片段说明（英文）](https://jellyfin.org/docs/general/server/metadata/media-segments/) 和 [读取插件说明（英文）](https://github.com/VTRunner/EdlToMediaSegments)。

例如 `Example.S01E01.mkv` 或 `Example.S01E01.strm` 对应 `Example.S01E01.edl`，各列为开始秒数、结束秒数、类型（0 片头，4 片尾）。

```text
35.200 125.600 0
2490.300 2610.500 4
```

## 识别范围

- 优先识别 OP、ED、Opening、Ending、片头、片尾曲等明确章节名。普通数字章节不采纳。
- 音频匹配要求同一目录、相同文件名前缀和季号、不同集号，例如 `剧名.S01E01.mkv`、`剧名.S01E02.mkv`。单集等待后续入库。其他命名只读章节。
- 提取第一音轨，最多前 10 分钟和后 8 分钟，各不超过全长一半。每集与前后各至多三集比较。片头 20–180 秒，片尾 20–300 秒。重复剧情、广告可能误判，混音或变速可能漏检。建议先预览。
- 整理完成后延迟 45 秒扫描配置目录，默认每天 03:00 扫描。扫描互斥，忙时跳过重复任务。缓存保存在插件数据目录 cache-v1，按文件路径、大小和修改时间复用。缓存无自动清理，清除所有权记录后已有 EDL 将按外部文件保护。换源后如提示需复核旧 EDL，请人工检查。
- STRM 默认关闭。开启时填写可信的初始主机名，如 `media.example.com,nas.lan`。只支持单行 HTTP(S) 直链，不支持自定义请求头。仅检查初始主机，重定向仍由 FFmpeg 处理，只使用可信来源。签名地址会出现在 FFmpeg 进程参数中。源站不支持定位时可能失败或读取大量数据。远端内容变更后需更新 STRM 文件修改时间。
- 当前由 Jellyfin 自己调度导入。未验证 Jellyfin 12.4 实机、真实 MoviePilot V3 宿主和各播放客户端。无云端数据库、画面识别或手动时间轴。

## 测试

Python 3.14 环境安装 NumPy、pytest，在 PATH 中提供 FFmpeg、FFprobe，执行 `python -m pytest -q`。使用合成音频及临时本地 HTTP 服务，无需真实媒体库。
