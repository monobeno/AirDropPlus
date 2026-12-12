"""Linux 移植层（TUI 版）。

设计原则：
- 上游 server.py / mdns.py 完全不改，只替换平台相关的四个角：剪贴板、通知、自启、提权。
- 所有系统调用集中在本包，Windows 侧代码保持原样（*_win.py）。
"""
__version__ = '1.7-linux'
