"""Compatibility import for sevolo.packages.compact."""
import sys
from sevolo.packages import compact as _package

sys.modules[__name__] = _package
