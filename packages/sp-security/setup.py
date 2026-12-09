"""Embed the content revision while setuptools builds the package."""

import importlib.util
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

_fingerprint = Path.cwd() / "fingerprint.py"
_spec = importlib.util.spec_from_file_location("sp_security_fingerprint", _fingerprint)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
content_revision = _module.content_revision


class build_py_with_revision(build_py):
    def run(self) -> None:
        super().run()
        package = Path(self.build_lib) / "sensor_platform" / "security"
        digest = content_revision(Path.cwd() / "src" / "sensor_platform" / "security")
        (package / "build_info.py").write_text(
            f'CONTENT_REVISION = "{digest}"\n',
            encoding="utf-8",
        )


setup(cmdclass={"build_py": build_py_with_revision})
