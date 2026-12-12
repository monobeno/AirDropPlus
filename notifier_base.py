"""通知器的公共接口与语言混入。

server.py 只依赖 INotifier 的四个方法，因此新增平台只需实现这个接口。
"""
from abc import ABC, abstractmethod
from typing import Optional


class INotifier(ABC):
    @abstractmethod
    def notify(self, title: str, msg: str):
        pass

    @abstractmethod
    def show_received_file(self, folder: str, filename: str, ori_filename: str) -> None:
        pass

    @abstractmethod
    def show_received_files(self, folder: str, ori_filename_list: list):
        pass

    @abstractmethod
    def show_future_files(self, folder: Optional[str], filename_list: list, to_mobile: bool):
        pass


class LangMixin:
    def __init__(self, language: str = "zh"):
        self.language = "en" if str(language).lower().startswith("en") else "zh"

    def _t(self, zh: str, en: str) -> str:
        return en if self.language == "en" else zh
