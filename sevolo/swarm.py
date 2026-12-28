"""Compatibility import for sevolo.packages.swarm."""
import sys
from sevolo.packages import swarm as _package

sys.modules[__name__] = _package
