"""Bootstrap the development environment and start VS Code."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Python 3.10 or newer is required.")
root = Path(__file__).resolve().parent
os.chdir(root)
env = root / ".venv"
scripts = env / ("Scripts" if os.name == "nt" else "bin")
python = scripts / "python.exe" if os.name == "nt" else scripts / "python"
stamp = env / "installed.toml"
project = (root / "pyproject.toml").read_bytes()
args = sys.argv[1:]
try:
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", env], check=True)
        stamp.unlink(missing_ok=True)
    if "--setup" in args or not stamp.exists() or stamp.read_bytes() != project:
        stamp.unlink(missing_ok=True)
        subprocess.run([python, "-m", "pip", "install", "--upgrade", "pip>=25.1"], check=True)
        subprocess.run([python, "-m", "pip", "install", "-e", ".", "--group", "dev"], check=True)
        stamp.write_bytes(project)
except subprocess.CalledProcessError as error:
    sys.exit(error.returncode)
if "--no-open" not in args:
    os.environ["VIRTUAL_ENV"] = str(env)
    os.environ["PATH"] = str(scripts) + os.pathsep + os.environ["PATH"]
    path = os.pathsep.join(p for p in os.get_exec_path() if Path(p).resolve() != root)
    # Windows looks in the current folder first, where this repo's own code.cmd is.
    os.chdir(env)
    editor = shutil.which("code", path=path)
    os.chdir(root)
    if not editor or Path(editor).resolve().parent == root:
        sys.exit("VS Code was not found on PATH.")
    sys.exit(subprocess.call([editor, ".", *(a for a in args if a != "--setup")]))
