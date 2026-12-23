"""实验工作区的创建与选择。每个进程只在启动时调用一次。"""

import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "workspace" / "shipping.py"


def new_workspace(folder: Path | None = None) -> Path:
    """返回已有目录或新副本。路径无效抛出 ValueError，读写失败抛出 OSError。"""
    if folder is not None:
        folder = folder.expanduser().resolve()
        if not folder.is_dir():
            raise ValueError(f"工作目录不存在或不是目录：{folder}")
        return folder
    parent = ROOT / ".work"
    parent.mkdir(exist_ok=True)
    target = Path(tempfile.mkdtemp(dir=parent))
    shutil.copyfile(EXAMPLE, target / EXAMPLE.name)
    return target
