"""S06 · 两种用户意图共用一种 FIFO 规则，但只有各自的调度点可以消费消息。"""

from collections import deque
from dataclasses import dataclass, field
from typing import Literal

from mini_pi.ai import UserMessage

type Mode = Literal["one-at-a-time", "all"]


@dataclass
class Inbox:
    """steering 在轮次边界可用，follow_ups 在自然停止点可用，默认每次只取一条。"""

    steering: deque[UserMessage] = field(default_factory=deque)
    follow_ups: deque[UserMessage] = field(default_factory=deque)

    steering_mode: Mode = "one-at-a-time"
    follow_up_mode: Mode = "one-at-a-time"

    def __post_init__(self) -> None:
        """检查两个独立的投递模式。不支持的模式抛出 ValueError。"""
        for mode in (self.steering_mode, self.follow_up_mode):
            if mode not in ("one-at-a-time", "all"):
                raise ValueError(f"未知投递模式 {mode}")

    def drain(self, *, idle: bool) -> list[tuple[UserMessage, str]]:
        """优先取插话，仅在 idle 时允许追问。一次只从同一队列取出带来源的消息。"""
        if self.steering:
            queue, kind, mode = self.steering, "steer", self.steering_mode
        elif idle and self.follow_ups:
            queue, kind, mode = self.follow_ups, "follow_up", self.follow_up_mode
        else:
            return []
        count = len(queue) if mode == "all" else 1
        return [(queue.popleft(), kind) for _ in range(count)]

    def take(self, *, idle: bool) -> UserMessage | None:
        """优先取插话，idle 为真时才允许取追问。无可用消息时返回 None。"""
        if self.steering:
            return self.steering.popleft()
        if idle and self.follow_ups:
            return self.follow_ups.popleft()
        return None

    def clear(self) -> None:
        """丢弃两类尚未投递的消息，返回 None。"""
        self.steering.clear()
        self.follow_ups.clear()


def add_modes(parser) -> None:
    """向章节命令行添加独立的插话与追问策略。非法选项由 argparse 报错。"""
    for name in ("--steering-mode", "--follow-up-mode"):
        parser.add_argument(name, choices=("one-at-a-time", "all"), default="one-at-a-time")
