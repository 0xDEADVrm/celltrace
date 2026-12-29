import os
import tempfile

os.environ["CELLTRACE_DATA"] = tempfile.mkdtemp(prefix="celltrace-test-")
os.environ.pop("CELLTRACE_LLM", None)
