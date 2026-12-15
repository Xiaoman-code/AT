"""具体设备驱动实现。

- :class:`FakeDriver`   内存假驱动，单测与本地联调用，不需要真机
- :class:`U2Driver`     uiautomator2 真机驱动，依赖可选安装
"""

from .fake import FakeDriver

__all__ = ["FakeDriver"]
