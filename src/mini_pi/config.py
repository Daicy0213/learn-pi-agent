"""从命令行和环境变量解析模型设置，不在导入时读取密钥。"""

import os
from dataclasses import dataclass, field

MAX_TURNS = 8
ENDPOINTS = {
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "compatible": "",
}


@dataclass(frozen=True)
class Settings:
    """选定的服务商、API 协议、模型、地址和仅供该服务使用的密钥。"""

    provider: str
    protocol: str
    model: str
    base_url: str
    api_key: str = field(repr=False)


def settings(
    provider: str | None = None, model: str | None = None, protocol: str | None = None
) -> Settings:
    """按命令行、环境变量、默认值的顺序解析三个选项。配置缺失或冲突抛出 ValueError。"""
    name = provider or os.getenv("LLM_PROVIDER") or "deepseek"
    if name not in ENDPOINTS:
        raise ValueError(f"未知的提供方 {name}，可选值为 {', '.join(ENDPOINTS)}。")
    default = "messages" if name == "anthropic" else "chat"
    api = protocol or os.getenv("LLM_PROTOCOL") or default
    if api not in {"messages", "chat"} or (name != "deepseek" and api != default):
        raise ValueError(f"本教程不支持 {name} 与 {api} 的组合。")

    prefix = name.upper()
    key = os.getenv(f"{prefix}_API_KEY", "").strip()
    if not key:
        raise ValueError(f"请先设置环境变量 {prefix}_API_KEY。")
    model = model or os.getenv("LLM_MODEL") or os.getenv(f"{prefix}_MODEL")
    if not model and name == "deepseek":
        model = "deepseek-flash"
    if not model:
        raise ValueError(f"请指定 --model 或设置 {prefix}_MODEL。")

    url = os.getenv(f"{prefix}_BASE_URL") or ENDPOINTS[name]
    if not url:
        raise ValueError(f"请设置 {prefix}_BASE_URL。")
    if name == "deepseek" and api == "messages":
        url = os.getenv("DEEPSEEK_MESSAGES_BASE_URL") or url.rstrip("/") + "/anthropic"
    return Settings(name, api, model, url, key)
