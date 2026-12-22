"""Регистрация всех хендлеров на общем Dispatcher.
Порядок импортов важен — фильтры срабатывают сверху вниз.
"""
from . import commands         # noqa: F401
from . import groups           # noqa: F401
from . import people           # noqa: F401
from . import notes            # noqa: F401
from . import admin            # noqa: F401
from . import inline           # noqa: F401
from . import service_cleanup  # noqa: F401