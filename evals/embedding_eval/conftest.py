"""Skip collecting this eval when its `eval` dependency group isn't installed (as in CI)."""

import importlib.util

collect_ignore_glob = [] if importlib.util.find_spec("numpy") else ["*.py"]
