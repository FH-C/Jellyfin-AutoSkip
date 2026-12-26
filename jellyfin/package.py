"""Build one Jellyfin plugin and update its entry in the shared catalog."""
import argparse
import datetime
import hashlib
import json
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PLUGINS = {
    "AutoSkip": {
        "checks": "Checks",
        "category": "Metadata",
        "guid": "b10a93d8-0649-4da3-b45f-14b6da3ae683",
        "name": "MoviePilot AutoSkip",
        "description": "读取本地视频或 STRM 旁的同名 EDL，向 Jellyfin 提供片头和片尾。",
        "overview": "导入 MoviePilot 智能跳片结果",
        "changelog": "修复 Jellyfin 12.4 启动时插件版本与路径为空、插件列表返回 500。",
    },
    "CinemaLink": {
        "checks": "CinemaChecks",
        "category": "General",
        "guid": "7207b691-c753-46ac-9865-750ed0f43a25",
        "name": "CinemaLink",
        "description": "按指定播放器的电影、儿童媒体库和片尾标记联动客厅灯光与窗帘。",
        "overview": "客厅影院联动",
        "changelog": "支持按设备和媒体库区分播放、暂停、恢复、片尾和停止状态。",
    },
}


def build(plugin):
    metadata = PLUGINS[plugin].copy()
    checks = ROOT / metadata.pop("checks")
    changelog = metadata.pop("changelog")
    project = ROOT / plugin
    assembly = f"Jellyfin.Plugin.{plugin}"
    spec = ET.parse(project / f"{assembly}.csproj")
    version = spec.findtext(".//Version")
    target = spec.findtext(".//TargetFramework")
    controller = spec.find(".//PackageReference[@Include='Jellyfin.Controller']")
    if not version or not target or controller is None or not controller.get("Version"):
        raise ValueError(f"{plugin} 项目缺少版本、目标框架或 Jellyfin.Controller 依赖")
    abi = controller.get("Version") + ".0"
    subprocess.run(["dotnet", "run", "--project", str(checks), "-c", "Release"], check=True)

    manifest = ROOT / "manifest.json"
    catalog = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    if not isinstance(catalog, list):
        raise ValueError("Jellyfin 插件清单必须为数组")
    entry = next((p for p in catalog if p.get("guid", "").lower() == metadata["guid"]), None)
    if entry is None:
        entry = {}
        catalog.append(entry)
    entry.update(metadata, owner="FH-C")

    dll = project / "bin" / "Release" / target / f"{assembly}.dll"
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        archive = Path(tmp) / f"{plugin}-{version}.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(zipfile.ZipInfo(dll.name), dll.read_bytes(), zipfile.ZIP_DEFLATED)
        release = {
            "version": version,
            "targetAbi": abi,
            "changelog": changelog,
            "checksum": hashlib.md5(archive.read_bytes()).hexdigest().upper(),
            "sourceUrl": f"https://raw.githubusercontent.com/FH-C/Jellyfin-AutoSkip/main/jellyfin/{archive.name}",
            "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        history = entry.get("versions", [])
        entry["versions"] = [release] + [v for v in history if v["version"] != version]
        staged = Path(tmp) / manifest.name
        staged.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        archive.replace(ROOT / archive.name)
        staged.replace(manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", nargs="?", choices=PLUGINS, default="AutoSkip")
    build(parser.parse_args().plugin)
