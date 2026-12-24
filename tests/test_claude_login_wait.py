"""Exercise the real Claude launch command with an isolated home and fake CLI."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


class LoginWaitTest(unittest.TestCase):
    def test_optional_login_wait(self):
        source = (Path(__file__).resolve().parents[1] / "hooks/spawn_child.sh").read_text()
        start = source.index("claude_child_launch_command() {")
        function = source[start:source.index("\n}", start) + 2]
        with tempfile.TemporaryDirectory(prefix="login test ") as folder:
            home = Path(folder)
            cli = home / ".local/bin/claude"
            cli.parent.mkdir(parents=True)
            cli.write_text("#!/bin/sh\necho launch >> \"$HOME/events\"\n")
            cli.chmod(0o700)
            (home / "cleanup-child-agent.sh").write_text(":")
            probe = home / ".local/libexec/claude-login-check/check.py"
            probe.parent.mkdir(parents=True)
            events = home / "events"
            for platform, result, expected in [
                ("darwin", None, ["launch"]),
                ("darwin", 0, ["wait", "launch"]),
                ("darwin", 1, ["wait", "launch"]),
                ("linux", 0, ["launch"]),
            ]:
                with self.subTest(platform=platform, result=result):
                    events.write_text("")
                    if result is not None:
                        probe.write_text("import sys\nfrom pathlib import Path\n"
                                         "(Path.home() / 'events').write_text(sys.argv[1] + '\\n')\n"
                                         f"sys.exit({result})\n")
                    env = dict(HOME=folder, PATH=os.defpath, CHILD_SHELL="/bin/bash",
                               AGENTSTACK_PYTHON=sys.executable, AGENTSTACK_HOOKS_DIR=folder,
                               CLAUDE_CHILD_BIN=str(cli), CLAUDE_CHILD_MODEL="test")
                    command = subprocess.check_output(
                        ["bash", "-c", function + f"\nOSTYPE={platform}; claude_child_launch_command"],
                        env=env, text=True)
                    subprocess.run(["bash", "-ec", shlex.split(command)[-1]], env=env, check=True)
                    self.assertEqual(events.read_text().splitlines(), expected)


if __name__ == "__main__":
    unittest.main()
