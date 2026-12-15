"""AT · App 自动化测试平台。

模块划分：

- ``at.types``      核心数据类型与异常
- ``at.interfaces`` Driver / DeviceProvider 抽象
- ``at.case``       YAML 用例模型与加载
- ``at.executor``   用例执行引擎
- ``at.drivers``    具体驱动实现（fake / uiautomator2）
- ``at.agent``      设备侧常驻进程
- ``at.server``     控制面 FastAPI 服务
"""

__version__ = "0.1.0"
