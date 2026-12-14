"""Install the upstream land estimator with VUStBench's pinned BlocksNet build."""
from pathlib import Path
import subprocess
import sys
import tempfile

REVISION = "b5db9536c4ef20b7f518833b7e2fa49415d1f809"
ROOT = Path(__file__).resolve().parents[1]


def install():
    with tempfile.TemporaryDirectory() as folder:
        def git(*args):
            subprocess.run(["git", *args], cwd=folder, check=True)

        git("init", "--quiet")
        git("fetch", "--depth=1", "https://github.com/IDUclub/Urbanomy.git", REVISION)
        git("checkout", "FETCH_HEAD", "--", "urbanomy", "README.rst", "LICENSE", "pyproject.toml")
        path = Path(folder) / "pyproject.toml"
        spec = path.read_text(encoding="utf-8")
        upstream = "blocksnet[full,ipynb]==1.0.0.a9"
        if spec.count(upstream) != 1:
            raise RuntimeError("Проверьте зависимость BlocksNet в новой версии Urbanomy.")
        # The estimator imports blocksnet.enums only. Keep the revision installed by core.
        path.write_text(spec.replace(upstream, "blocksnet==1.0.0a9.post2"), encoding="utf-8")
        subprocess.run([sys.executable, "-m", "pip", "install", "-c", str(ROOT / "constraints.txt"), folder], check=True)


if __name__ == "__main__":
    install()
