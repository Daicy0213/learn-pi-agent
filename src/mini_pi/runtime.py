"""旧版示例的兼容导入。新入口分别使用 cli、config、workspace 和 ai。"""

from openai import OpenAI

from mini_pi.ai.providers.openai_compatible import checked_reply
from mini_pi.cli import run_cli
from mini_pi.config import MAX_TURNS, settings
from mini_pi.workspace import EXAMPLE, ROOT, new_workspace

__all__ = [
    "EXAMPLE",
    "MAX_TURNS",
    "ROOT",
    "checked_reply",
    "make_client",
    "model_name",
    "new_workspace",
    "run_cli",
]


def make_client() -> OpenAI:
    """为旧版脚本建立 DeepSeek 客户端，缺少密钥时抛出 ValueError。"""
    config = settings("deepseek", protocol="chat")
    return OpenAI(api_key=config.api_key, base_url=config.base_url, timeout=45, max_retries=0)


def model_name() -> str:
    """按旧配置返回 DeepSeek 模型名，无需创建客户端。"""
    import os

    return os.getenv("DEEPSEEK_MODEL") or "deepseek-flash"
