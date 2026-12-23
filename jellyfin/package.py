"""Build the catalog and a versioned, dependency-free Jellyfin plugin ZIP."""
import datetime
import hashlib
import json
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent
project = root / "AutoSkip"
spec = ET.parse(next(project.glob("*.csproj")))
version = spec.findtext(".//Version")
abi = spec.find(".//PackageReference").get("Version") + ".0"
subprocess.run(["dotnet", "run", "--project", str(root/"Checks"), "-c", "Release"], check=True)
dll = project / "bin/Release/net10.0/Jellyfin.Plugin.AutoSkip.dll"
archive = root / f"AutoSkip-{version}.zip"
with zipfile.ZipFile(archive, "w") as z:
    z.writestr(zipfile.ZipInfo(dll.name), dll.read_bytes(), zipfile.ZIP_DEFLATED)
catalog = [{
    "category": "Metadata",
    "guid": "b10a93d8-0649-4da3-b45f-14b6da3ae683",
    "name": "MoviePilot AutoSkip",
    "description": "读取本地视频或 STRM 旁的同名 EDL，向 Jellyfin 提供片头和片尾。",
    "overview": "导入 MoviePilot 智能跳片结果",
    "owner": "FH-C",
    "versions": [{
        "version": version,
        "targetAbi": abi,
        "changelog": "修复 Jellyfin 12.4 启动时插件版本与路径为空、插件列表返回 500。",
        "checksum": hashlib.md5(archive.read_bytes()).hexdigest().upper(),
        "sourceUrl": f"https://raw.githubusercontent.com/FH-C/Jellyfin-AutoSkip/main/jellyfin/{archive.name}",
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    }]
}]
(root/"manifest.json").write_text(json.dumps(catalog, indent=2, ensure_ascii=False)+"\n")
