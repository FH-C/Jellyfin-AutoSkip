"""MoviePilot native settings and last-run report for EpisodeArtwork."""

DEFAULTS = {
    "enabled": False,
    "roots": "",
    "chinese_roots": "",
    "server": "",
    "mapping": "",
    "titles": True,
    "frames": True,
    "preview": True,
    "once": False,
}


def _alert(text, color="info", **props):
    return {
        "component": "VAlert",
        "props": {
            "variant": "tonal",
            "density": "compact",
            "color": color,
            "class": "mb-3 text-break",
            "text": text,
            **props,
        },
    }


def _switch(key, label):
    return {
        "component": "VSwitch",
        "props": {"model": key, "label": label, "color": "primary", "hide-details": True},
    }


def _row(*items, width=6):
    return {
        "component": "VRow",
        "props": {"dense": True, "class": "mb-2"},
        "content": [
            {"component": "VCol", "props": {"cols": 12, "md": width}, "content": [item]} for item in items
        ],
    }


def _path_field(key, label, example):
    return {
        "component": "VTextarea",
        "props": {
            "model": key,
            "label": label,
            "placeholder": example,
            "rows": 2,
            "auto-grow": True,
            "class": "mb-2",
        },
    }


def form():
    fields = [
        _row(_switch("enabled", "启用剧集补全"), _switch("once", "保存后运行一次")),
        _alert(
            "首次运行建议保留「仅预览」。核对报告后，关闭预览，再次勾选「保存后运行一次」并保存即可写入。",
        ),
        _switch("preview", "仅预览，不写入媒体目录"),
        {"component": "VCardText", "props": {"class": "px-0 pb-2 font-weight-medium"}, "text": "扫描范围"},
        {
            "component": "VTextField",
            "props": {
                "model": "server",
                "label": "MoviePilot 中的 Jellyfin 服务器名称",
                "placeholder": "仅启用一台 Jellyfin 时可留空",
                "class": "mb-2",
            },
        },
        _path_field("roots", "电视剧目录 · 每行一个 MP 可读的绝对路径", "/media/电视剧"),
        _path_field(
            "mapping", "路径映射 · 每行 Jellyfin 前缀 => MP 前缀，相同时留空", "/tv => /media/电视剧"
        ),
        _alert("只检查指定目录内已被 Jellyfin 收录的本地剧集。已有图片和视频文件保持原样。", "secondary"),
        {"component": "VCardText", "props": {"class": "px-0 py-2 font-weight-medium"}, "text": "补全方式"},
        _switch("frames", "TMDB 缺图或集号冲突时，从本集截取画面"),
        _switch("titles", "补全单集标题"),
        _path_field("chinese_roots", "中文剧集目录 · 可选，每行一个 MP 目录", "/media/电视剧/国产剧"),
        _alert(
            "留空时只补已有 NFO 的「第 X 集」占位名。指定中文目录后，还可为带英文片源前缀的中文期名新建 NFO，"
            "并在剧情与季集一致时替换 EP 加分辨率的占位名。混合语言的目录请按剧填写。"
        ),
        _alert(
            "优先使用 TMDB 单集剧照，截图会调用 FFmpeg。仅在季集匹配可靠时写入 NFO，替换前自动备份，保留其他标题。",
            "secondary",
            **{"class": "mt-2 text-break"},
        ),
    ]
    return [{"component": "VForm", "content": fields}], DEFAULTS.copy()


def _details(rows):
    panels = []
    for start in range(0, min(len(rows), 100), 20):
        batch = rows[start : start + 20]
        panels.append(
            {
                "component": "VExpansionPanel",
                "content": [
                    {
                        "component": "VExpansionPanelTitle",
                        "text": f"剧集明细 · {start + 1}–{start + len(batch)}",
                    },
                    {
                        "component": "VExpansionPanelText",
                        "content": [
                            _alert(
                                str(item.get("note") or ""),
                                "secondary",
                                title=str(item.get("name") or "未命名剧集"),
                            )
                            for item in batch
                        ],
                    },
                ],
            }
        )
    return {"component": "VExpansionPanels", "props": {"multiple": True}, "content": panels}


def page(result):
    if not result:
        return [
            _alert("暂无报告。请填写电视剧目录，启用插件并勾选「保存后运行一次」，先预览缺失的剧照和标题。")
        ]

    preview = result.get("preview", True)
    counts = result.get("counts") or {}
    errors = counts.get("errors", 0)
    mode = "预览报告 · 未写入媒体目录" if preview else "写入报告"
    stamp = result.get("time") or ""
    message = result.get("message") or ""
    header = " · ".join(part for part in (mode, stamp) if part)
    report = [_alert(message, "warning" if errors else "info", title=header)]
    if "episodes" not in result and not counts:
        return report

    metrics = [
        ("检查剧集", result.get("episodes", 0), "primary"),
        ("可补剧照" if preview else "已写入剧照", counts.get("official", 0) + counts.get("copy", 0), "info"),
        ("可尝试截图" if preview else "已写入截图", counts.get("frames", 0), "info"),
        ("可补标题" if preview else "已写入标题", counts.get("titles", 0), "primary"),
        ("跳过", counts.get("skipped", 0), "secondary"),
        ("错误", errors, "error" if errors else "success"),
    ]
    report.append(
        {
            "component": "VRow",
            "props": {"dense": True, "class": "mb-3"},
            "content": [
                {
                    "component": "VCol",
                    "props": {"cols": 6, "md": 4},
                    "content": [
                        {
                            "component": "VCard",
                            "props": {"title": str(n), "subtitle": label, "color": color, "variant": "tonal"},
                        }
                    ],
                }
                for label, n, color in metrics
            ],
        }
    )
    rows = result.get("rows") or []
    if rows:
        if len(rows) > 100:
            report.append(_alert(f"共 {len(rows)} 条明细，仅展示前 100 条。", "secondary"))
        report.append(_details(rows))
    return report
