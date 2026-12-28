"""Compatibility import for sevolo.packages.memory."""
import sys
from sevolo.packages import memory as _package

sys.modules[__name__] = _package
