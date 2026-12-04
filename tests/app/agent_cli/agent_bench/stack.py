"""One fixture stack. Only ever runs inside the namespace made by ns.sh.

Starts the fake Slack, a headless sway, one desktop signed in to the synthetic workspace only,
and (MCP builds) a socat relay from a Unix socket to the desktop's loopback MCP port so that an
agent outside the namespace can reach it. Writes ready.json, then waits for a `stop` file.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

assert not any(Path('/home').iterdir()), 'must run inside ns.sh (every home directory must be hidden)'
assert {x.split(':')[0].strip() for x in Path('/proc/net/dev').read_text().splitlines()[2:]} == {'lo'}, 'loopback only'

import fixture_data as fd
from fake_slack import Fixture

ap = argparse.ArgumentParser()
ap.add_argument('--root', required=True)
ap.add_argument('--kind', choices=['cli', 'mcp'], required=True)
ap.add_argument('--desktop', required=True)
ap.add_argument('--anchor', type=int, required=True)
ap.add_argument('--port', type=int, default=0)
ap.add_argument('--compact', type=int, default=0)
ap.add_argument('--token', default='')
ap.add_argument('--slack-delay-ms', type=float, default=0)
a = ap.parse_args()
root = Path(a.root)
home, rt = root / 'home', root / 'run'
for d in (root, home, rt, root / 'wl', root / 'wl' / 'run'):
    d.mkdir(mode=0o700, exist_ok=True)
base = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', LC_ALL='C.UTF-8', WLR_BACKENDS='headless', WLR_RENDERER='pixman',
            WLR_LIBINPUT_NO_DEVICES='1', MSGA_SSH_HOST='')
procs = []


def spawn(cmd, env, log):
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=open(log, 'w'), stderr=subprocess.STDOUT, env=env)
    procs.append(p)
    return p


def wait(cond, p, seconds, what):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if p.poll() is not None:
            raise RuntimeError(f'process exited {p.returncode} while waiting for {what}')
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise RuntimeError(f'timeout waiting for {what}')


def stop_all(*_):
    for p in reversed(procs):
        if p.poll() is None:
            p.terminate()
    for p in reversed(procs):
        try:
            p.wait(4)
        except subprocess.TimeoutExpired:
            p.kill()
    sys.exit(0)


signal.signal(signal.SIGTERM, stop_all)
try:
    fixture = Fixture(root / 'tls', a.anchor, root / 'slack-requests.jsonl', a.slack_delay_ms)
    wl_env = dict(base, HOME=str(root / 'wl'), XDG_RUNTIME_DIR=str(root / 'wl' / 'run'))
    (root / 'sway.conf').write_text('output HEADLESS-1 resolution 1280x720\ndefault_border none\nfocus_follows_mouse no\n')
    comp = spawn(['sway', '-D', 'noatomic', '-c', str(root / 'sway.conf')], wl_env, root / 'sway.log')
    wrt = root / 'wl' / 'run'
    sw = wait(lambda: next(wrt.glob('sway-ipc*.sock'), None), comp, 20, 'sway ipc')
    display = wait(lambda: next((v for v in wrt.glob('wayland-*') if v.is_socket()), None), comp, 20, 'wayland display')

    env = dict(base, HOME=str(home), XDG_RUNTIME_DIR=str(rt), XDG_CONFIG_HOME=str(home / 'config'),
               XDG_CACHE_HOME=str(home / 'cache'), XDG_DATA_HOME=str(home / 'data'), XDG_STATE_HOME=str(home / 'state'),
               WAYLAND_DISPLAY=str(display), SWAYSOCK=str(sw), PLAT_BACKEND='wayland', MSGA_EXECUTABLE=a.desktop,
               MSGA_SLACK_API_BASE=fixture.url, SSL_CERT_FILE=fixture.ca)
    config = home / 'config' / 'msga'
    config.mkdir(mode=0o700, parents=True, exist_ok=True)

    def write(path, obj):
        path.write_text(obj if isinstance(obj, str) else json.dumps(obj))
        path.chmod(0o600)

    finance = fd.build(a.anchor)['by_name']['finance-ops']
    write(config / 'workspaces.json', {'active': 'slack:' + fd.TEAM, 'workspaces': [
        {'service': 'slack', 'id': fd.TEAM, 'displayName': fd.TEAM_NAME,
         'auth': json.dumps({'xoxp': fd.TOKEN, 'workspaceUrl': f'https://{fd.DOMAIN}.slack.com/'})}]})
    if a.kind == 'mcp':
        # Only the attachment gate is opened (for the one channel that holds the documents); every write gate stays off.
        write(config / 'settings.json', {'mcpEnabled': True, 'mcpPort': a.port, 'mcpAttachment': finance,
                                         'mcpCompactSchemas': bool(a.compact), 'autoUpdates': False})
        write(config / 'mcp-token', a.token)
    else:
        write(config / 'settings.json', {'autoUpdates': False})
        write(config / 'agent-cli-permissions.json', {'v': 1, 'workspaces': {fd.TEAM: {'files download': [finance]}}})

    desk = spawn([a.desktop], env, root / 'desktop.log')

    def window():
        tree = json.loads(subprocess.check_output(['swaymsg', '-s', str(sw), '-r', '-t', 'get_tree'], env=env))
        q = [tree]
        while q:
            n = q.pop()
            if n.get('app_id') == 'msga' and n.get('pid') == desk.pid:
                return True
            q += n['nodes'] + n['floating_nodes']
        return False

    def listening():
        for line in Path('/proc/net/tcp').read_text().splitlines()[1:]:
            c = line.split()
            if c[1] == f'0100007F:{a.port:04X}' and c[3] == '0A':
                return True
        return False

    wait(window, desk, 40, 'desktop window')
    wait(lambda: fixture.calls > 0, desk, 40, 'first authenticated fixture Slack call')
    if a.kind == 'mcp':
        wait(listening, desk, 40, 'MCP listener')
        sock = root / 'mcp.sock'
        if sock.exists():
            sock.unlink()
        relay = spawn(['socat', f'UNIX-LISTEN:{sock},fork,mode=600', f'TCP:127.0.0.1:{a.port},nodelay'], env, root / 'relay-in.log')
        wait(sock.exists, relay, 10, 'relay socket')
    # let the desktop finish its start-up traffic: wait until the fake Slack has been quiet for 3 s
    last, quiet = fixture.calls, time.monotonic()
    until = time.monotonic() + 60
    while time.monotonic() < until and time.monotonic() - quiet < 3:
        time.sleep(0.25)
        if fixture.calls != last:
            last, quiet = fixture.calls, time.monotonic()
    write(root / 'ready.json', dict(desktop_pid=desk.pid, api_url=fixture.url, startup_slack_calls=fixture.calls,
                                    total_messages=fixture.workspace.w['total_messages'], anchor=a.anchor,
                                    env={k: env[k] for k in ('HOME', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                                                             'XDG_DATA_HOME', 'XDG_STATE_HOME')}))
    while not (root / 'stop').exists():
        if desk.poll() is not None:
            write(root / 'died.json', dict(desktop_exit=desk.returncode, at=time.time()))
            break
        time.sleep(0.5)
except Exception as e:  # the runner reads this file instead of a traceback on a terminal
    (root / 'error.txt').write_text(repr(e))
    raise
finally:
    stop_all()
