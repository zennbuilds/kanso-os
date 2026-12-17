"""Start user applications independently of the shell or launcher service."""
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from desktop_session import ENVIRONMENT


def launch(argv, cwd=None):
    if not argv or any(not isinstance(value, str) or '\0' in value for value in argv):
        raise RuntimeError('The application command is invalid.')
    executable = shutil.which(argv[0])
    if not executable:
        raise RuntimeError(f'{argv[0]} is not installed.')
    # A new POSIX session alone still belongs to the caller's systemd cgroup.
    # Move the launch boundary before exec/fork; GIO's later main-PID scope
    # cannot reliably collect children that an application has already forked.
    unit = 'app-kanso-' + uuid.uuid4().hex + '.service'
    try:
        working_dir = Path(cwd) if cwd is not None else Path.cwd()
        if not working_dir.is_dir():
            working_dir = Path.home()
    except OSError:
        working_dir = Path.home()
    command = ['systemd-run', '--user', '--quiet', '--collect', '--no-ask-password',
               '--unit=' + unit, '--slice=app.slice', '--property=Type=exec',
               '--property=ExitType=cgroup', '--expand-environment=no',
               '--property=PartOf=kanso-desktop-session.target',
               '--working-directory=' + str(working_dir)]
    for key in ENVIRONMENT:
        if key in os.environ:
            command.append('--setenv=' + key + '=' + os.environ[key])
    command += ['--', executable, *argv[1:]]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=4)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError('The application could not be started independently. Try again.') from error
    if result.returncode:
        raise RuntimeError((result.stderr or 'The application could not be started.').strip()[:500])
    return unit


def desktop_file(path):
    if not path or not Path(path).is_file():
        raise RuntimeError('The application desktop entry is unavailable.')
    return launch(['gio', 'launch', str(path)])


if __name__ == '__main__':
    import sys
    try:
        launch(sys.argv[1:])
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
