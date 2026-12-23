# Jellyfin 智能跳片 · MoviePilot V3

MoviePilot 端 v0.1.5。读取视频章节，或比较同季不同集重复出现的音频，在媒体旁生成 本仓库配套 Jellyfin 插件使用的 EDL 文件。默认只预览。不会重封装视频，也不会直接操作 Jellyfin 数据库。

## 安装与试用

1. 在 MoviePilot V3 插件市场添加仓库 `https://github.com/FH-C/Jellyfin-AutoSkip`。也可以用宿主的 `PLUGIN_LOCAL_REPO_PATHS` 指向本仓库根目录。确认 MoviePilot 容器内能运行 `ffmpeg`、`ffprobe`，V3 依赖清单声明了 NumPy。
2. 启用插件，在媒体根目录中填写 **MoviePilot 容器里** 的绝对路径。先选一季，例如 `/media/tv/示例剧/Season 01`。保留「仅预览」，勾选立即扫描，保存。详情页显示上一次扫描统计与最近 80 项结果。
3. 核对时间，关闭预览，再勾选立即扫描。目录需允许 MoviePilot 写入。已有 EDL 以及用户改过的 EDL 会保留。多个扩展名共用同一个文件名时只能使用一份 EDL。
4. Jellyfin 12.4 后台打开「插件 → 仓库」，添加名称 `MoviePilot AutoSkip` 和地址 `https://raw.githubusercontent.com/FH-C/Jellyfin-AutoSkip/main/jellyfin/manifest.json`。从目录安装 **MoviePilot AutoSkip** 并重启。也可以将 [安装包](jellyfin/AutoSkip-0.1.0.1.zip) 解压到 Jellyfin 插件目录下的独立子目录后重启。
5. 在媒体库设置的媒体片段提供程序中启用 MoviePilot AutoSkip。若此前装了 EdlToMediaSegments，请关闭其对应提供程序以避免重复。无需重新生成已有 EDL。两个容器都要能读取同一目录中的媒体和 EDL。只在使用本项目 EDL 约定的库启用，其他软件可能将类型 0 用于剪切或广告。
6. 已有 EDL 首次安装后在 Jellyfin 后台运行「媒体分段扫描」。以后 MP 默认在每批新增或更新 EDL 后请求一次媒体分段扫描。客户端播放设置中为片头和片尾选择提示或自动跳过。不同客户端的支持程度不同。参考 [Jellyfin 媒体片段说明（英文）](https://jellyfin.org/docs/general/server/metadata/media-segments/)。

例如 `Example.S01E01.mkv` 或 `Example.S01E01.strm` 对应 `Example.S01E01.edl`，各列为开始秒数、结束秒数、类型（0 片头，4 片尾）。

```text
35.200 125.600 0
2490.300 2610.500 4
```

## 自动通知 Jellyfin

复用 MoviePilot 已启用的 Jellyfin 地址和 API 密钥，需要有管理计划任务的权限。只有一个 Jellyfin 时名称可留空，多台时填写 MP 中的准确名称。请使用无需重定向的服务地址。可在插件设置中关闭自动触发。

预览不会请求 Jellyfin。首次成功写入会记录待发送标记，整批完成后仅提交一次。无变化且无待发送标记时不触发。若服务离线、任务正忙或提交失败，将保留标记到下次正式扫描重试。提交成功只表示服务器接受了任务，执行结果见 Jellyfin 计划任务。新视频需要先进入 Jellyfin 媒体库。

## 识别范围

- 优先识别 OP、ED、Opening、Ending、片头、片尾曲等明确章节名。普通数字章节不采纳。
- 音频匹配按同目录、同剧名前缀与季号分组，按集号排序。支持 `EP02.HD1080p`、`E11.220117`、`剧名.S01E01`、`鱿鱼游戏第09集`、`剧名第二季第十集`、`第九话`。优先采用 SxxExx，缺少季号时尝试读取 Season 02、s2 或 第二季 目录，默认第一季。仅集号命名时请每部剧单独放一个目录。
- 未识别集号时仅解析章节。同集多个版本不能互相匹配。显示「等待同季其他集」时，新增同组集数后再次扫描即可。邻集仅有章节时按需补提对照指纹。「未匹配到重复音频」表示已比较但没有通过筛选的片段。
- 从 v0.1.1 升级后，下次扫描会重新判断中文集号及旧空结果，复用可用指纹。预览模式仍不写入文件。
- 跳过 `._` 附属文件、@eaDir 和 #recycle。季目录下单集文件夹与视频的剧名和 SxxExx 相同时，按上级季目录归组。
- 提取第一音轨，最多前 10 分钟和后 8 分钟，各不超过全长一半。每集与前后各至多三集比较。片头 20–180 秒，片尾 20–300 秒。重复剧情、广告可能误判，混音或变速可能漏检。建议先预览。
- 整理完成后延迟 45 秒扫描配置目录，默认每天 03:00 扫描。扫描互斥，忙时跳过重复任务。缓存保存在插件数据目录 cache-v1，按文件路径、大小和修改时间复用。缓存无自动清理，清除所有权记录后已有 EDL 将按外部文件保护。换源后如提示需复核旧 EDL，请人工检查。
- 预览切换到写入会遍历目录并核对文件状态。某集读取失败时保留同组其余结果（包括未匹配项），下次只重试失败项。失败项恢复后会更新同组匹配。旧版未保存的结果需要补算一次。
- STRM 默认关闭。开启时填写可信的初始主机名，如 `media.example.com,nas.lan`。只支持单行 HTTP(S) 直链，不支持自定义请求头。仅检查初始主机，重定向仍由 FFmpeg 处理，只使用可信来源。签名地址会出现在 FFmpeg 进程参数中。源站不支持定位时可能失败或读取大量数据。远端内容变更后需更新 STRM 文件修改时间。
- 未验证 Jellyfin 12.4 实机、真实 MoviePilot V3 宿主和各播放客户端。无云端数据库、画面识别或手动时间轴。

## 测试

Python 3.14 环境安装 NumPy、pytest，在 PATH 中提供 FFmpeg、FFprobe，执行 `python -m pytest -q`。使用合成音频及临时本地 HTTP 服务，无需真实媒体库。


### Jellyfin 插件开发

安装 .NET 10 SDK 后执行 `dotnet run --project jellyfin/Checks -c Release`，检查服务注册、视频和 STRM 路径、时间精度及异常输入。发布时更新项目版本并执行 `python3 jellyfin/package.py`，提交生成的 ZIP 和清单。插件只读媒体旁的 EDL，忽略不合法或超出已知时长的行，跳过存在重叠区间或超过 64 KiB 的文件。无需给 Jellyfin 媒体目录写权限。
