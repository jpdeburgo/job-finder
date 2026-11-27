"""Tests for setup.sh (macOS/Linux) and setup.ps1 (Windows).

setup.sh is run with --dry-run on a made-up machine: PATH holds this
machine's ordinary commands minus everything the script looks for (python,
node, brew, pyenv, ...), plus small fakes standing in for the ones a test
wants (uname says Darwin, python3 says it's 3.9.6, ...). Nothing is installed.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SETUP_SH = ROOT / "setup.sh"
SETUP_PS1 = ROOT / "setup.ps1"

# What setup.sh looks for; hidden from it unless a test fakes them.
LOOKED_FOR = {
    "uname", "node", "npm", "npx", "pipenv", "pipx", "pyenv", "nvm", "brew", "xcode-select", "sudo",
    "apt-get", "apt", "dnf", "yum", "pacman", "zypper",
}

pytestmark = pytest.mark.skipif(os.name == "nt", reason="setup.sh is for macOS and Linux")


def _looked_for(name):
    return name in LOOKED_FOR or name.startswith(("python", "pip"))


@pytest.fixture(scope="module")
def system_bin(tmp_path_factory):
    """This machine's commands, minus the ones setup.sh looks for."""
    directory = tmp_path_factory.mktemp("system-bin")
    for source in ("/usr/local/bin", "/usr/bin", "/bin"):
        if not os.path.isdir(source):
            continue
        for name in os.listdir(source):
            target = directory / name
            path = os.path.join(source, name)
            if _looked_for(name) or target.exists() or not os.access(path, os.X_OK):
                continue
            target.symlink_to(path)
    return directory


class Machine:
    """A made-up machine for setup.sh: fake commands and a home directory."""

    def __init__(self, tmp_path, system_bin):
        self.bin = tmp_path / "fake-bin"
        self.bin.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.system_bin = system_bin
        self.shell = "/bin/bash"
        self.linux()

    def command(self, name, script, directory=None):
        path = (directory or self.bin) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return path

    def linux(self, arch="x86_64", manager="apt-get"):
        self.command("uname", f'case "$1" in -s) echo Linux ;; -m) echo {arch} ;; esac')
        for other in ("apt-get", "dnf", "yum", "pacman", "zypper"):
            (self.bin / other).unlink(missing_ok=True)
        if manager:
            self.command(manager, "exit 0")
            self.command("sudo", 'exec "$@"')
        return self

    def macos(self, brew=True, command_line_tools=True):
        self.command("uname", 'case "$1" in -s) echo Darwin ;; -m) echo arm64 ;; esac')
        self.command("xcode-select", f"exit {0 if command_line_tools else 2}")
        (self.bin / "apt-get").unlink(missing_ok=True)
        if brew:
            self.command("brew", 'if [ "$1" = --prefix ] && [ -z "$2" ]; then echo /opt/homebrew; else exit 1; fi')
        self.shell = "/bin/zsh"
        return self

    def python(self, version, name="python3", managed=False, directory=None):
        """A Python that answers setup.sh's probe with ``version``."""
        path = (directory or self.bin) / name
        self.command(name, f"printf '%s\\n' {version} {path} {int(managed)}", directory)
        return self

    def node(self, version, npm=True):
        self.command("node", f"echo {version}")
        if npm:
            self.command("npm", "echo 10.9.0")
        return self

    def pipenv(self):
        self.command("pipenv", 'echo "pipenv, version 2026.10.3"')
        return self

    def pyenv(self, versions=("3.11.9", "3.12.1", "3.12.11", "3.13.2")):
        listing = "\\n".join(f"  {v}" for v in versions)
        self.command("pyenv", f'case "$1" in root) echo {self.home}/.pyenv ;; install) printf "{listing}\\n" ;; esac',
                     self.home / ".pyenv" / "bin")
        return self

    def nvm(self):
        (self.home / ".nvm").mkdir()
        (self.home / ".nvm" / "nvm.sh").write_text("nvm() { :; }\n")
        return self

    def run(self, *args, stdin=subprocess.DEVNULL):
        env = {
            "PATH": f"{self.bin}:{self.system_bin}",
            "HOME": str(self.home),
            "SHELL": self.shell,
            "LANG": "C",
        }
        result = subprocess.run(
            ["bash", str(SETUP_SH), *args], env=env, stdin=stdin, capture_output=True, text=True, timeout=60
        )
        result.out = result.stdout + result.stderr
        return result

    def dry_run(self):
        result = self.run("--dry-run")
        assert result.returncode == 0, result.out
        return result.out


@pytest.fixture
def machine(tmp_path, system_bin):
    return Machine(tmp_path, system_bin)


def commands(output):
    """The commands a dry run would run, in order."""
    return [line.strip()[2:] for line in output.splitlines() if line.strip().startswith("$ ")]


# --- Nothing missing ----------------------------------------------------------------------


def test_with_everything_installed_it_only_installs_the_projects_dependencies(machine):
    machine.python("3.12.3", managed=True).pipenv().node("v24.11.0")

    output = machine.dry_run()

    assert "Job Finder setup: Linux (x86_64), apt-get" in output
    assert f"found 3.12.3 ({machine.bin / 'python3'})" in output
    assert "found v24.11.0, npm 10.9.0" in output
    assert commands(output) == [
        f'cd "{ROOT}/backend" && "{machine.bin}/pipenv" install --dev --python "{machine.bin}/python3"',
        f'cd "{ROOT}/frontend" && npm install',
    ]


def test_it_needs_no_confirmation_when_nothing_is_missing(machine):
    machine.python("3.12.3").pipenv().node("v22.13.0")
    machine.command("pipenv", 'echo "pipenv, version 2026.10.3"; exit 0')  # install --dev "succeeds"
    machine.command("npm", 'echo 10.9.0')

    result = machine.run()  # not a terminal, no --yes

    assert result.returncode == 0, result.out
    assert "==> Done" in result.out


# --- Python -------------------------------------------------------------------------------


def test_a_mac_with_only_its_old_python_gets_pyenv_and_python_3_12_from_homebrew(machine):
    machine.macos().python("3.9.6").pipenv().node("v24.11.0")

    output = machine.dry_run()

    assert "Job Finder setup: macOS (arm64), Homebrew" in output
    assert f"found 3.9.6 ({machine.bin / 'python3'}), too old -> install pyenv, then Python 3.12 with it" in output
    ran = commands(output)
    brew = machine.bin / "brew"
    assert ran[:3] == [
        f"{brew} install openssl readline sqlite3 xz tcl-tk@8 libb2 zstd zlib pkgconfig",
        f"{brew} install pyenv",
        "/opt/homebrew/bin/pyenv install --skip-existing 3.12.x",  # where Homebrew puts it
    ]
    assert ran[3].endswith(f'install --dev --python "{machine.home}/.pyenv/versions/3.12.x/bin/python3"')
    assert "your default python is unchanged" in output


def test_a_mac_without_the_command_line_tools_installs_them_first(machine):
    machine.macos(command_line_tools=False).pipenv().node("v24.11.0")

    assert commands(machine.dry_run())[0] == "xcode-select --install"


def test_linux_without_python_gets_build_tools_pyenv_and_python(machine):
    machine.linux(manager="apt-get").pipenv().node("v24.11.0")

    output = machine.dry_run()

    assert "Python 3.11+     not found -> install pyenv, then Python 3.12 with it" in output
    ran = commands(output)
    assert ran[0] == "sudo apt-get update"
    assert ran[1].startswith("sudo apt-get install -y make build-essential libssl-dev")
    assert ran[2] == "curl -fsSL https://pyenv.run | bash"
    assert ran[3] == f"{machine.home}/.pyenv/bin/pyenv install --skip-existing 3.12.x"


@pytest.mark.parametrize("manager, expected", [
    ("dnf", "sudo dnf install -y make gcc patch"),
    ("pacman", "sudo pacman -S --needed --noconfirm base-devel"),
    ("zypper", "sudo zypper install -y gcc automake"),
])
def test_build_tools_come_from_the_systems_package_manager(machine, manager, expected):
    machine.linux(manager=manager).pipenv().node("v24.11.0")

    assert commands(machine.dry_run())[0].startswith(expected)


def test_pyenv_already_installed_is_used_for_the_newest_3_12(machine):
    machine.pyenv().pipenv().node("v24.11.0")

    output = machine.dry_run()

    assert f"not found -> install Python 3.12 with pyenv ({machine.home}/.pyenv/bin/pyenv)" in output
    assert "pyenv.run" not in output
    assert f"{machine.home}/.pyenv/bin/pyenv install --skip-existing 3.12.11" in commands(output)


def test_a_python_pyenv_installed_before_is_found_even_when_pyenv_isnt_set_up(machine):
    machine.python("3.10.12").pipenv().node("v24.11.0")
    versions = machine.home / ".pyenv" / "versions" / "3.12.4" / "bin"
    machine.python("3.12.4", directory=versions)

    output = machine.dry_run()

    assert f"found 3.12.4 ({versions / 'python3'})" in output
    assert not [command for command in commands(output) if "pyenv install" in command or "pyenv.run" in command]


def test_the_default_python3_is_preferred_to_other_versions(machine):
    machine.python("3.12.3").python("3.14.0", name="python3.14").pipenv().node("v24.11.0")

    assert f"found 3.12.3 ({machine.bin / 'python3'})" in machine.dry_run()


def test_a_newer_python_is_used_when_the_default_is_too_old(machine):
    machine.python("3.10.12").python("3.12.3", name="python3.12").pipenv().node("v24.11.0")

    assert f"found 3.12.3 ({machine.bin / 'python3.12'})" in machine.dry_run()


# --- pipenv -------------------------------------------------------------------------------


def test_pipenv_comes_from_pipx_when_pipx_is_installed(machine):
    machine.python("3.12.3").node("v24.11.0").command("pipx", "exit 0")

    assert commands(machine.dry_run())[:2] == ["pipx install pipenv", "pipx ensurepath"]


def test_with_a_system_python_pip_wont_install_into_pipx_comes_from_the_package_manager(machine):
    machine.python("3.12.3", managed=True).node("v24.11.0")

    assert commands(machine.dry_run())[:3] == ["sudo apt-get install -y pipx", "pipx install pipenv", "pipx ensurepath"]


def test_homebrew_provides_pipx_on_a_mac_with_homebrews_python(machine):
    machine.macos().python("3.13.1", managed=True).node("v24.11.0")

    assert commands(machine.dry_run())[0] == f"{machine.bin / 'brew'} install pipx"


def test_otherwise_pipx_is_installed_with_pip_for_that_python(machine):
    machine.python("3.12.3").node("v24.11.0")
    python = machine.bin / "python3"

    assert commands(machine.dry_run())[:3] == [
        f"{python} -m pip install --user --upgrade pipx",
        f"{python} -m pipx install pipenv",
        f"{python} -m pipx ensurepath",
    ]


# --- Node.js ------------------------------------------------------------------------------


@pytest.mark.parametrize("version, ok", [
    ("v20.19.0", False),   # firebase-admin needs 22
    ("v22.12.0", False),   # jsdom needs 22.13
    ("v22.13.0", True),
    ("v23.11.0", False),   # odd releases aren't supported by vitest
    ("v24.0.0", True),
    ("v25.1.0", False),
    ("v26.2.0", True),
])
def test_which_node_versions_will_do(machine, version, ok):
    machine.python("3.12.3").pipenv().node(version).nvm()

    output = machine.dry_run()

    if ok:
        assert f"found {version}, npm 10.9.0" in output
        assert "nvm install" not in output
    else:
        assert f"found {version}, which won't do -> install the current LTS with nvm" in output
        assert "nvm install --lts && nvm alias default 'lts/*'" in output


def test_without_node_nvm_is_installed_into_the_login_shells_profile(machine):
    machine.macos().python("3.12.3").pipenv()

    output = machine.dry_run()

    assert "Node.js 22.13+  not found -> install nvm, then the current LTS with it" in output
    ran = commands(output)
    profile = machine.home / ".zshrc"
    assert ran[0] == f"touch {profile}"
    assert ran[1] == (
        "curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh "
        f'| PROFILE="{profile}" bash'
    )


def test_node_without_npm_is_replaced_by_nvms(machine):
    machine.python("3.12.3").pipenv().node("v24.11.0", npm=False).nvm()

    assert "found v24.11.0 without npm -> install the current LTS with nvm" in machine.dry_run()


# --- Asking first, and other systems --------------------------------------------------------


def test_it_asks_before_installing_and_wont_guess_without_a_terminal(machine):
    machine.python("3.12.3").node("v24.11.0")  # pipenv missing

    result = machine.run()

    assert result.returncode == 1
    assert "some tools need installing (above). Run it in a terminal to confirm, or pass --yes." in result.out
    assert "==> pipenv" not in result.out


@pytest.mark.parametrize("system", ["MINGW64_NT-10.0-22631", "MSYS_NT-10.0", "CYGWIN_NT-10.0"])
def test_windows_shells_are_sent_to_setup_ps1(machine, system):
    machine.command("uname", f'echo {system}')

    result = machine.run("--dry-run")

    assert result.returncode == 1
    assert "powershell -ExecutionPolicy Bypass -File setup.ps1" in result.out


def test_unknown_options_are_refused(machine):
    result = machine.run("--bogus")
    assert result.returncode == 2
    assert "unknown option --bogus" in result.out


def test_help_is_the_scripts_own_description(machine):
    result = machine.run("--help")
    assert result.returncode == 0
    assert result.out.startswith("Set up Job Finder on macOS or Linux")
    assert "--dry-run" in result.out and "set -euo" not in result.out


# --- Static checks ----------------------------------------------------------------------------


def test_setup_sh_is_executable():
    assert os.access(SETUP_SH, os.X_OK)


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck isn't installed")
def test_setup_sh_passes_shellcheck():
    result = subprocess.run(["shellcheck", str(SETUP_SH)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_setup_ps1_parses():
    tree_sitter = pytest.importorskip("tree_sitter")
    powershell = pytest.importorskip("tree_sitter_powershell")
    parser = tree_sitter.Parser(tree_sitter.Language(powershell.language()))

    tree = parser.parse(SETUP_PS1.read_bytes())

    errors = []

    def find(node):
        if node.type == "ERROR" or node.is_missing:
            errors.append(f"line {node.start_point[0] + 1}: {node.text[:80]!r}")
        for child in node.children:
            find(child)

    find(tree.root_node)
    assert not errors, errors
