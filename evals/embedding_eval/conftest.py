"""Skip collecting this eval when its `eval` dependency group isn't installed (as in CI)."""

import importlib.util

# numpy is a main dependency since #41, so check for a package only the eval group installs.
collect_ignore_glob = [] if importlib.util.find_spec("psutil") else ["*.py"]
