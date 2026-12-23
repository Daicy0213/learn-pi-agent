"""供后续章节复用的 S12 接口。"""

from s12_skills.cli import App, assemble, launch, model_config, options, run, workspace
from s12_skills.code import Skill, discover, expand, install

__all__ = [
    "App",
    "Skill",
    "assemble",
    "discover",
    "expand",
    "install",
    "launch",
    "model_config",
    "options",
    "run",
    "workspace",
]
