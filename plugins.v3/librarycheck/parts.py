"""Identify explicit split files, not ordinary episode numbering."""
import re
from pathlib import Path

NUMBERED = re.compile(r"(?i)(?<![a-z])(?:part|pt|cd|disc|disk)[ ._-]*0*([1-9]\d?)(?!\d)")
CHINESE = re.compile(r"(?:[（(【\[ ._-]|(?<=集))([上中下])(?:篇|半集|部|集)?(?=[）)】\] ._-]|$)")


def part(path):
    stem = Path(path).stem
    match = NUMBERED.search(stem)
    if match:
        return str(int(match[1]))
    match = CHINESE.search(stem)
    return match[1] if match else ""


def classify(paths):
    """Keep ambiguous mixes visible; only suppress distinct, explicit parts."""
    ids = [part(p) for p in paths]
    if not all(ids) or len(set(ids)) != len(ids):
        return "疑似重复版本"
    if all(i.isdigit() for i in ids):
        if sorted(map(int,ids)) != list(range(1,len(ids)+1)):
            return "分段编号不连续，请核对"
    elif set(ids) not in ({"上","下"},{"上","中","下"}):
        return "分段编号不连续，请核对"
    return "已识别分段（不计重复）"
