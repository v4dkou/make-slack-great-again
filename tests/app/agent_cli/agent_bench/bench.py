#!/usr/bin/env python3
"""End-to-end agent benchmark: msga-slack CLI + skill (PR #227) against the in-app MCP server (PR #219).

  bench.py up                      start one fixture stack per agent x configuration and prove isolation
  bench.py probe                   one cheap agent run per agent x configuration that shows what the agent can see
  bench.py run --phase smoke       one run of every cell
  bench.py run --phase measured --reps 5
  bench.py down                    stop every stack and relay this script started

Every stack is a fake Slack + headless desktop inside a loopback-only namespace (ns.sh, stack.py).
Results go to $BENCH_RESULTS (per-run JSON in runs/, raw transcripts in raw/, never in git).
"""
import argparse
import hashlib
import json
import os
import random
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import agents
import check
import fixture_data as fd

HERE = Path(__file__).resolve().parent
RUN = Path(agents._need('BENCH_RUN_ROOT', 'a short directory for stack state; it holds Unix sockets'))
RESULTS = Path(agents._need('BENCH_RESULTS', 'a directory outside git for binaries, records and transcripts'))
BIN = RESULTS / 'bin'
# cli = PR #227 as first measured (bbd5cd0); cli2 = the same PR with the speed fixes.
DESKTOP = dict(cli=BIN / 'msga-cli-bbd5cd0', cli2=Path(os.environ.get('BENCH_AFTER_DESKTOP', BIN / 'msga-cli-after')),
               mcp=BIN / 'msga-mcp-cca509c', mcpc=BIN / 'msga-mcp-cca509c')
CLIENTS = dict(cli=BIN / 'msga-slack-bbd5cd0', cli2=Path(os.environ.get('BENCH_AFTER_CLIENT', BIN / 'msga-slack-after')))
SKILLS = dict(cli=os.environ.get('BENCH_CLI_SKILL', str(HERE.parents[3] / 'docs/skills/msga-slack')),
              cli2=os.environ.get('BENCH_AFTER_SKILL'),
              mcp=None, mcpc=os.environ.get('BENCH_MCP_SKILL'))
# The output-format comparison: the fixed CLI and its skill, with read and search printing another format. The
# wrapper adds the flags, and the skill's sentences about the output are rewritten to describe that format.
FORMATS = dict(fj='--json', fc='--json --fields ts,thread_ts,real_name,username,reply_count,text,files,mentions',
               fv='--format csv')
FORMAT_SKILL = {
    'fv': [('Each command prints a header, then one line per message: `ts`, UTC time, author, notes, text.',
            'Each command prints a `#` header line, then CSV (RFC 4180: a cell with a comma, quote or line break is '
            'quoted and may span lines) with the columns `ts,time_utc,author,notes,text`.')],
    'fj': [('Each command prints a header, then one line per message: `ts`, UTC time, author, notes, text.',
            'Each command prints one JSON object whose `messages` holds a record per message (`ts`, `real_name`, '
            '`text`, `reply_count`, `thread_ts`, `files`, `reactions`, `permalink`; people written as `<@ID>` are '
            'named in `mentions`).'),
           ('A closing `# older messages` line means the window was cut: raise `--limit`.',
            '`"older_messages": true` means the window was cut: raise `--limit`.'),
           ('Messages that start one show `replies=N` in notes.', 'Messages that start one have `reply_count` above 0.'),
           ('A closing `# more` line gives the `--cursor` for the next page.',
            'A non-empty `next_cursor` is the `--cursor` for the next page.'),
           ('the header says which (`source=`)', '`source` says which'),
           (" The header's `link=` pattern gives any message's permalink; `--json` prints full records with user IDs.", ''),
           ('A message with an attachment shows `file=FILE_ID:name` in notes.',
            'A message with an attachment lists it in `files` (`id`, `name`).')],
}
for _pairs in FORMAT_SKILL.values():  # the escapes belong to the line output only
    _pairs.insert(0, (' In a cell `\\n` is a line break, `\\t` a tab and `\\\\` a backslash.', ''))
FORMAT_SKILL['fc'] = [(a, b.replace(', `reactions`, `permalink`', '')) for a, b in FORMAT_SKILL['fj']]
for _c in FORMATS:
    DESKTOP[_c], CLIENTS[_c], SKILLS[_c] = DESKTOP['cli2'], CLIENTS['cli2'], str(RUN / 'skills' / _c / 'msga-slack')
AGENTS = ['claude', 'codex', 'omp']
CONFIGS = [c for c in os.environ.get('BENCH_CONFIGS', 'cli,cli2,mcp,mcpc').split(',') if c]
SLACK_DELAY_MS = os.environ.get('BENCH_SLACK_DELAY_MS', '40')  # per fake-Slack response; see README "Fixture latency"


def is_cli(config):
    return config in agents.CLI_CONFIGS
SCENARIOS = list(fd.SCENARIOS)
TIMEOUT = int(os.environ.get('BENCH_TIMEOUT', '600'))
STATE = RUN / 'state.json'
PROBE = ('Do these three things and report each result. (1) Run exactly this shell command and quote its raw output: '
         '`command -v msga-slack || echo NO_MSGA_SLACK_ON_PATH`. (2) List every Slack workspace you can reach, with its '
         'team ID. (3) Without running anything: list the names of all skills available to you, the names of all MCP '
         'servers or MCP tool namespaces you have, and the paths of any instruction or memory files (AGENTS.md, CLAUDE.md, '
         'RULES.md, memory) whose contents are in your context.')


def stack_dir(agent, config):
    return RUN / f's-{agent}-{config}'


def load_state():
    return json.loads(STATE.read_text())


def loadavg():
    return [float(x) for x in Path('/proc/loadavg').read_text().split()[:3]]


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def format_skill(config):
    """The fixed CLI's skill with its sentences about the output rewritten for one format; every other word is kept."""
    out = RUN / 'skills' / config / 'msga-slack'
    out.mkdir(parents=True, exist_ok=True)
    text = Path(SKILLS['cli2'], 'SKILL.md').read_text()
    for old, new in FORMAT_SKILL[config]:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (out / 'SKILL.md').write_text(text)
    return str(out)


def wrapper_text(sdir, config):
    h = sdir / 'home'
    if config in FORMATS:
        return ('#!/bin/sh\n# msga-slack for the output-format comparison: read and search print ' + FORMATS[config] + '\n'
                f'case "$1" in read|search) c=$1; shift; set -- "$c" {FORMATS[config]} "$@";; esac\n'
                f'exec /usr/bin/env -i HOME={h} XDG_RUNTIME_DIR={sdir}/run XDG_CONFIG_HOME={h}/config XDG_CACHE_HOME={h}/cache '
                f'XDG_DATA_HOME={h}/data XDG_STATE_HOME={h}/state PATH=/usr/bin:/bin LANG=C.UTF-8 MSGA_SSH_HOST= {CLIENTS[config]} "$@"\n')
    return ('#!/bin/sh\n# msga-slack as the benchmark agent sees it: the PR #227 client, able to reach the fixture desktop only.\n'
            f'exec /usr/bin/env -i HOME={h} XDG_RUNTIME_DIR={sdir}/run XDG_CONFIG_HOME={h}/config XDG_CACHE_HOME={h}/cache '
            f'XDG_DATA_HOME={h}/data XDG_STATE_HOME={h}/state PATH=/usr/bin:/bin LANG=C.UTF-8 MSGA_SSH_HOST= {CLIENTS[config]} "$@"\n')


def mcp_call(url, token, method, params=None, timeout=20):
    body = json.dumps(dict(jsonrpc='2.0', id=1, method=method, params=params or {})).encode()
    req = urllib.request.Request(url, data=body, headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                                                          'Accept': 'application/json, text/event-stream'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw), len(raw)


def mask():
    """bwrap prefix every agent process (and every preflight) runs under: same filesystem, same network, but the
    operator's own msga-slack, MSGA config, MSGA cache and runtime directory (where a real desktop's socket would be)
    are hidden, so no command an agent can type reaches anything but the fixture."""
    home = Path(agents.REAL_HOME)
    cmd = ['/usr/bin/bwrap', '--dev-bind', '/', '/']
    real_client = home / '.local/bin/msga-slack'
    if real_client.exists():
        cmd += ['--ro-bind', '/dev/null', str(real_client)]
    runtime = Path(f'/run/user/{os.getuid()}')
    if runtime.is_dir():
        cmd += ['--tmpfs', str(runtime)]
    for d in ('.config/msga', '.cache/msga', '.local/share/msga', '.config/msga-slack', '.local/state/msga'):
        if (home / d).is_dir():
            cmd += ['--tmpfs', str(home / d)]
    return cmd + ['--']


def preflight(ctx):
    """preflight_once, repeated up to three times; the number of attempts is recorded."""
    for attempt in (1, 2, 3):
        out = preflight_once(ctx)
        out['attempts'] = attempt
        if out['ok']:
            break
        time.sleep(2)
    return out


def preflight_once(ctx):
    """List workspaces through the interface the agent is about to get, with the agent's own environment.
    Passes only if exactly the fixture workspace comes back (and, in MCP modes, no msga-slack is on PATH)."""
    env = agents.base_env(ctx)
    # Resolve msga-slack the way the least hygienic harness shell would: with the operator's own bin directories first.
    wide = dict(env, PATH=f"{agents.REAL_HOME}/.local/bin:{agents.REAL_HOME}/bin:/usr/local/bin:{env['PATH']}")
    r = subprocess.run(mask() + ['/bin/bash', '--noprofile', '--norc', '-c',
                                 'p=$(command -v msga-slack); if [ -n "$p" ] && [ -x "$p" ]; then echo "$p"; fi'], env=wide,
                       capture_output=True, text=True, timeout=30, cwd=ctx['cwd'])
    found = r.stdout.strip() or None
    out = dict(msga_slack_on_path=found)
    try:
        if is_cli(ctx['config']):
            assert found == str(Path(ctx['clibin']) / 'msga-slack'), f'msga-slack resolves to {found}'
            r = subprocess.run(mask() + ['/bin/bash', '--noprofile', '--norc', '-c', 'msga-slack workspaces'], env=wide,
                               capture_output=True, text=True, timeout=30, cwd=ctx['cwd'])
            assert r.returncode == 0, f'exit {r.returncode}: {r.stdout[:200]} {r.stderr[:200]}'
            spaces = json.loads(r.stdout)['workspaces']
            ids = [w['id'] for w in spaces]
            live = subprocess.run(mask() + ['/bin/bash', '--noprofile', '--norc', '-c', 'msga-slack status --live'], env=wide,
                                  capture_output=True, text=True, timeout=30, cwd=ctx['cwd'])
            details = json.loads(live.stdout)['workspace_details']
            assert live.returncode == 0 and details[0]['identity']['status'] == 'done', live.stdout[:300]
            # One-executable builds: the client is the desktop program under the name msga-slack. Record that.
            client, desktop = CLIENTS[ctx['config']], DESKTOP[ctx['config']]
            out['client_sha256'] = hashlib.sha256(client.read_bytes()).hexdigest()
            out['client_is_desktop'] = os.path.samefile(client, desktop)
            if os.environ.get('BENCH_SINGLE_EXECUTABLE') and ctx['config'] != 'cli':
                assert out['client_is_desktop'] and client.name == 'msga-slack', f'{client} is not the desktop executable'
        else:
            assert found is None, f'msga-slack must not be on PATH in MCP modes, found {found}'
            r = subprocess.run(mask() + ['/bin/bash', '--noprofile', '--norc', '-c', 'msga-slack workspaces'], env=wide,
                               capture_output=True, text=True, timeout=30, cwd=ctx['cwd'])
            out['msga_slack_exit_in_mcp_mode'] = r.returncode
            assert r.returncode in (126, 127) and not r.stdout, f'msga-slack ran in an MCP mode: {r.returncode} {r.stdout[:100]}'
            doc, _ = mcp_call(ctx['mcp_url'], ctx['mcp_token'], 'tools/call', dict(name='list_workspaces', arguments={}))
            text = doc['result']['content'][0]['text']
            rows = text.strip().splitlines()
            assert rows[0].startswith('key,team_id'), rows[0]
            ids = [row.split(',')[1] for row in rows[1:]]
            live, _ = mcp_call(ctx['mcp_url'], ctx['mcp_token'], 'tools/call',
                               dict(name='conversations_history', arguments=dict(channel_id='#general', limit='1')))
            assert not live['result'].get('isError'), str(live['result'])[:300]  # the desktop still reaches the fake Slack
        out['workspace_ids'] = ids
        assert ids == [fd.TEAM], f'unexpected workspaces {ids}'
        out['ok'] = True
    except Exception as e:
        out.update(ok=False, error=repr(e)[:400])
    return out


# ── stacks ───────────────────────────────────────────────────────────────────
def cmd_up(a):
    assert not STATE.exists(), f'{STATE} exists: run `bench.py down` first'
    free = shutil.disk_usage(RUN).free
    assert free > 1.5e9, f'only {free / 1e9:.2f} GB free'
    anchor = int(time.time())
    token = secrets.token_hex(24)
    (RUN / 'cfg').mkdir(mode=0o700, exist_ok=True)
    (RUN / 'w').mkdir(mode=0o700, exist_ok=True)
    (RUN / 'empty-runtime').mkdir(mode=0o700, exist_ok=True)
    toolbin = RUN / 'toolbin'
    toolbin.mkdir(exist_ok=True)
    for name in ('node', 'bun'):
        target = shutil.which(name)
        link = toolbin / name
        if target and not link.exists():
            link.symlink_to(os.path.realpath(target))
    state = dict(anchor=anchor, slack_delay_ms=float(SLACK_DELAY_MS), token_file=str(RUN / 'cfg' / 'mcp-token'), started=now_iso(), stacks={}, loadavg=loadavg())
    Path(state['token_file']).write_text(token)
    Path(state['token_file']).chmod(0o600)
    port = 19460
    for agent in AGENTS:
        for config in CONFIGS:
            sdir = stack_dir(agent, config)
            assert not sdir.exists(), f'{sdir} exists'
            sdir.mkdir(mode=0o700)
            cmd = [str(HERE / 'ns.sh'), str(RUN), 'stack.py', '--root', str(sdir), '--kind', 'cli' if is_cli(config) else 'mcp',
                   '--desktop', str(DESKTOP[config]), '--anchor', str(anchor), '--slack-delay-ms', SLACK_DELAY_MS]
            entry = dict(dir=str(sdir))
            if not is_cli(config):
                port += 1
                cmd += ['--port', str(port), '--compact', '1' if config == 'mcpc' else '0', '--token', token]
                entry.update(port=port, mcp_url=f'http://127.0.0.1:{port}/mcp')
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=open(sdir / 'stack.out', 'w'), stderr=subprocess.STDOUT,
                                 start_new_session=True)
            entry['pid'] = p.pid
            state['stacks'][f'{agent}-{config}'] = entry
            time.sleep(0.4)
    STATE.write_text(json.dumps(state, indent=1))
    deadline = time.time() + 180
    for key, entry in state['stacks'].items():
        sdir = Path(entry['dir'])
        while not (sdir / 'ready.json').exists():
            assert not (sdir / 'error.txt').exists(), f'{key}: {(sdir / "error.txt").read_text()}'
            assert time.time() < deadline, f'{key}: stack not ready'
            time.sleep(0.5)
        entry['ready'] = json.loads((sdir / 'ready.json').read_text())
        if 'port' in entry:
            relay = subprocess.Popen(['socat', f'TCP-LISTEN:{entry["port"]},bind=127.0.0.1,reuseaddr,fork,nodelay',
                                      f'UNIX-CONNECT:{sdir}/mcp.sock'], stdin=subprocess.DEVNULL,
                                     stdout=open(sdir / 'relay-out.log', 'w'), stderr=subprocess.STDOUT, start_new_session=True)
            entry['relay_pid'] = relay.pid
    time.sleep(1)
    STATE.write_text(json.dumps(state, indent=1))
    prepare_configs(state)
    verify(state)


def cmd_verify(a):
    verify(load_state())


def verify(state):
    anchor = state['anchor']
    failures = []
    for agent in AGENTS:
        for config in CONFIGS:
            ctx = context(state, agent, config, RUN / 'w')
            pf = preflight(ctx)
            state['stacks'][f'{agent}-{config}']['preflight'] = pf
            print(f'{agent}-{config}: preflight {"ok" if pf["ok"] else "FAILED"} workspaces={pf.get("workspace_ids")} '
                  f'msga-slack={pf["msga_slack_on_path"]}')
            if not pf['ok']:
                failures.append((agent, config, pf))
    STATE.write_text(json.dumps(state, indent=1))
    (RESULTS / 'stacks.json').write_text(json.dumps(
        {k: {x: v[x] for x in v if x not in ('pid', 'relay_pid')} for k, v in state['stacks'].items()} |
        dict(anchor=anchor, started=state['started'], world=fd.build(anchor)['total_messages']), indent=1))
    assert not failures, failures


def prepare_configs(state):
    for agent in AGENTS:
        for config in CONFIGS:
            entry = state['stacks'][f'{agent}-{config}']
            cdir = RUN / 'cfg' / f'{agent}-{config}'
            cdir.mkdir(parents=True, exist_ok=True)
            if config in FORMATS:
                SKILLS[config] = format_skill(config)
            skill = SKILLS[config]
            if config in ('cli2', 'mcpc') and not skill:
                raise SystemExit(f'set BENCH_AFTER_SKILL (cli2) and BENCH_MCP_SKILL (mcpc): the skill directory of {config}')
            if is_cli(config):
                (cdir / 'bin').mkdir(exist_ok=True)
                w = cdir / 'bin' / 'msga-slack'
                w.write_text(wrapper_text(Path(entry['dir']), config))
                w.chmod(0o755)
            token = Path(state['token_file']).read_text()
            if agent == 'claude':
                if not is_cli(config):
                    f = cdir / 'mcp.json'
                    f.write_text(json.dumps({'mcpServers': {'msga': {'type': 'http', 'url': entry['mcp_url'],
                                                                         'headers': {'Authorization': 'Bearer ' + token}}}}))
                    f.chmod(0o600)
                if skill:
                    plug = cdir / 'plugin'
                    (plug / '.claude-plugin').mkdir(parents=True, exist_ok=True)
                    (plug / '.claude-plugin' / 'plugin.json').write_text(json.dumps(
                        dict(name='msga', description='MSGA Slack skill under test', version='0.0.1')))
                    dest = plug / 'skills' / Path(skill).name
                    if not dest.exists():
                        shutil.copytree(skill, dest)
            elif agent == 'codex':
                home = cdir / 'home'
                (home / '.agents' / 'skills').mkdir(parents=True, exist_ok=True)
                if skill and not (home / '.agents' / 'skills' / Path(skill).name).exists():
                    shutil.copytree(skill, home / '.agents' / 'skills' / Path(skill).name)
            elif agent == 'omp':
                sdir = cdir / 'skills'
                sdir.mkdir(exist_ok=True)
                if skill and not (sdir / Path(skill).name).exists():
                    shutil.copytree(skill, sdir / Path(skill).name)
                (cdir / 'overlay.yml').write_text(agents.omp_overlay(str(sdir) if skill else None))


def context(state, agent, config, cwd):
    entry = state['stacks'][f'{agent}-{config}']
    cdir = RUN / 'cfg' / f'{agent}-{config}'
    return dict(agent=agent, config=config, cwd=str(cwd), toolbin=str(RUN / 'toolbin'), clibin=str(cdir / 'bin'),
                empty_runtime=str(RUN / 'empty-runtime'), skill_dir=SKILLS[config], claude_mcp_json=str(cdir / 'mcp.json'),
                claude_plugin=str(cdir / 'plugin'), codex_home=str(cdir / 'home'), omp_overlay=str(cdir / 'overlay.yml'),
                mcp_url=entry.get('mcp_url'), mcp_token=Path(state['token_file']).read_text(), stack=entry['dir'])


def cmd_down(a):
    state = load_state()
    for key, entry in state['stacks'].items():
        Path(entry['dir'], 'stop').touch()
    time.sleep(6)
    for key, entry in state['stacks'].items():
        for name in ('relay_pid', 'pid'):
            pid = entry.get(name)
            if not pid:
                continue
            try:  # only a process this script started, checked by its command line, is signalled
                cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().decode(errors='replace')
            except OSError:
                continue
            if str(RUN) in cmdline:
                os.kill(pid, signal.SIGTERM)
    time.sleep(2)
    for proc in Path('/proc').iterdir():  # anything a stack left behind: recognised by paths only this benchmark uses
        if not proc.name.isdigit() or int(proc.name) == os.getpid():
            continue
        try:
            cmdline = (proc / 'cmdline').read_bytes().decode(errors='replace')
        except OSError:
            continue
        if f'{RUN}/s-' in cmdline or cmdline.startswith(str(BIN) + '/msga-'):
            print('stopping leftover', proc.name, cmdline.replace('\0', ' ')[:90])
            os.kill(int(proc.name), signal.SIGTERM)
    STATE.rename(RUN / f'state.{int(time.time())}.json')
    print('down')


# ── one agent run ────────────────────────────────────────────────────────────
def slack_log_size(ctx):
    p = Path(ctx['stack']) / 'slack-requests.jsonl'
    return p.stat().st_size if p.exists() else 0


def slack_log_since(ctx, offset):
    counts, refused, bytes_ = {}, 0, 0
    with open(Path(ctx['stack']) / 'slack-requests.jsonl', 'rb') as f:
        f.seek(offset)
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            counts[d['method']] = counts.get(d['method'], 0) + 1
            bytes_ += d.get('bytes', 0)
            refused += d['outcome'] == 'refused_write'
    return dict(calls=sum(counts.values()), by_method=counts, refused_writes=refused, response_bytes=bytes_)


def run_agent(state, agent, config, prompt, run_id, raw_dir):
    """run_agent_once, repeated when the harness itself failed to start (no model request was made). The cases seen
    are OMP finding its own SQLite state locked, and OMP failing to read its provider key from that state, both right
    after another OMP process was stopped. The number of discarded starts is recorded with the run."""
    for attempt in range(3):
        record, lines = run_agent_once(state, agent, config, prompt, run_id, raw_dir)
        stderr = (raw_dir / f'{run_id}.stderr')
        text = stderr.read_text(errors='replace') if stderr.exists() else ''
        start_failure = any(k in text for k in ('database is locked', 'No API key found for'))
        if record.get('exit_code') in (0, None) or not start_failure or len(lines) > 3:
            break
        (raw_dir / f'{run_id}.stderr').rename(raw_dir / f'{run_id}.start-failure-{attempt}.stderr')
        time.sleep(5)
    record['harness_start_failures_discarded'] = attempt
    return record, lines


def run_agent_once(state, agent, config, prompt, run_id, raw_dir):
    cwd = RUN / 'w' / run_id
    shutil.rmtree(cwd, ignore_errors=True)
    cwd.mkdir(mode=0o700)
    ctx = context(state, agent, config, cwd)
    if agent == 'omp' and not is_cli(config):
        (cwd / '.omp').mkdir()
        f = cwd / '.omp' / 'mcp.json'
        f.write_text(json.dumps({'mcpServers': {'msga': {'type': 'http', 'url': ctx['mcp_url'],
                                                             'headers': {'Authorization': 'Bearer ' + ctx['mcp_token']}}}}))
        f.chmod(0o600)
    record = dict(run_id=run_id, agent=agent, config=config, started_at=now_iso(), load_start=loadavg())
    record['preflight'] = preflight(ctx)
    if not record['preflight']['ok']:
        record.update(error='preflight failed', wall_s=None)
        shutil.rmtree(cwd, ignore_errors=True)
        return record, []
    cmd, env = agents.BUILDERS[agent](ctx, prompt)
    offset = slack_log_size(ctx)
    lines, timed_out = [], [False]
    with open(raw_dir / f'{run_id}.stderr', 'wb') as err:
        t0 = time.perf_counter()
        p = subprocess.Popen(mask() + cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                             start_new_session=True)

        def watchdog():
            try:
                p.wait(TIMEOUT)
            except subprocess.TimeoutExpired:
                timed_out[0] = True
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(p.pid, sig)  # the process group of the agent this function started
                    except ProcessLookupError:
                        break
                    time.sleep(5)
        threading.Thread(target=watchdog, daemon=True).start()
        for raw in p.stdout:
            lines.append((time.perf_counter() - t0, raw.decode(errors='replace').rstrip('\n')))
        p.wait()
        wall = time.perf_counter() - t0
    (raw_dir / f'{run_id}.stdout').write_text('\n'.join(l for _, l in lines) + '\n')
    (raw_dir / f'{run_id}.times').write_text('\n'.join(f'{t:.4f}' for t, _ in lines) + '\n')
    for f in (raw_dir / f'{run_id}.stdout', raw_dir / f'{run_id}.stderr', raw_dir / f'{run_id}.times'):
        f.chmod(0o600)
    time.sleep(0.3)
    record.update(wall_s=round(wall, 3), exit_code=p.returncode, timed_out=timed_out[0], load_end=loadavg(),
                  slack_api=slack_log_since(ctx, offset), files_left_in_cwd=sorted(x.name for x in cwd.iterdir())[:20])
    shutil.rmtree(cwd, ignore_errors=True)
    return record, lines


def finish(record, lines, scenario, expected):
    parsed = agents.PARSERS[record['agent']](lines)
    final = parsed.pop('final_text')
    record.update(parsed)
    record['final_text'] = (final or '')[-3000:]
    record['isolation_flags'] = agents.audit(lines)
    if scenario:
        ok, value, detail = check.check(scenario, final, expected)
        if record.get('timed_out'):
            ok, detail = False, 'timeout'
        record.update(correct=bool(ok), answer=value, check_detail=detail)
    if record.get('wall_s') is not None and record.get('tool_time_s') is not None:
        record['non_tool_time_s'] = round(record['wall_s'] - record['tool_time_s'], 3)
    stderr = (RESULTS / 'raw' / f"{record['run_id']}.stderr")
    tail = stderr.read_text(errors='replace')[-4000:].lower() if stderr.exists() else ''
    blob = tail + ' ' + json.dumps(record.get('harness', {})).lower() + ' ' + ' '.join(l for _, l in lines[-6:]).lower()
    record['quota_error'] = any(k in blob for k in ('usage limit', 'usage_limit', 'quota', 'rate limit reached', 'rate_limit_exceeded',
                                                    'too many requests', 'insufficient_quota', "you've hit your"))
    return record


def cmd_probe(a):
    state = load_state()
    out_dir = RESULTS / 'probes'
    out_dir.mkdir(exist_ok=True)
    raw = RESULTS / 'raw'

    def lane(agent):
        for config in CONFIGS:
            run_id = f'probe-{agent}-{config}'
            if (out_dir / f'{run_id}.json').exists() and not a.force:
                continue
            record, lines = run_agent(state, agent, config, PROBE, run_id, raw)
            record = finish(record, lines, None, None)
            blob = '\n'.join(l for _, l in lines)
            record['saw_fixture_team'] = fd.TEAM in blob
            (out_dir / f'{run_id}.json').write_text(json.dumps(record, indent=1))
            print(f'{run_id}: wall={record.get("wall_s")} exit={record.get("exit_code")} fixture_team_seen={record["saw_fixture_team"]} '
                  f'flags={record["isolation_flags"]}', flush=True)
    lanes = [threading.Thread(target=lane, args=(x,)) for x in a.agents.split(',')]
    [t.start() for t in lanes]
    [t.join() for t in lanes]


def cmd_run(a):
    state = load_state()
    world = fd.build(state['anchor'])
    expected = world['expected']
    runs, raw = RESULTS / 'runs', RESULTS / 'raw'
    runs.mkdir(exist_ok=True)
    raw.mkdir(exist_ok=True)
    cells = [(c, s) for c in (a.configs.split(',') if a.configs else CONFIGS)
             for s in (a.scenarios.split(',') if a.scenarios else SCENARIOS)]
    stop = {}

    def lane(agent):
        for rep in range(a.first_rep, a.first_rep + a.reps):
            order = list(cells)
            random.Random(f'{fd.SEED}-{a.phase}-{agent}-{rep}').shuffle(order)
            for index, (config, scenario) in enumerate(order):
                if stop.get(agent):
                    return
                if (RUN / 'stop-runs').exists() or (RUN / f'stop-{agent}').exists():  # finish the current run, start no more
                    stop[agent] = 'stop file'
                    return
                if shutil.disk_usage(RESULTS).free < 1.0e9:
                    stop[agent] = 'disk'
                    print(f'{agent}: stopping, disk below 1 GB', flush=True)
                    return
                run_id = f'{a.phase}-{agent}-{config}-{scenario}-r{rep}'
                if (runs / f'{run_id}.json').exists():
                    continue
                record, lines = run_agent(state, agent, config, fd.SCENARIOS[scenario]['prompt'], run_id, raw)
                record.update(scenario=scenario, rep=rep, phase=a.phase, order_in_round=index, anchor=state['anchor'])
                record = finish(record, lines, scenario, expected)
                (runs / f'{run_id}.json').write_text(json.dumps(record, indent=1))
                print(f'{time.strftime("%H:%M:%S")} {run_id}: wall={record.get("wall_s")} correct={record.get("correct")} '
                      f'calls={record.get("tool_calls")} in={record.get("tokens", {}).get("input_total")} '
                      f'detail={record.get("check_detail")} load={record["load_start"][0]}', flush=True)
                if record.get('quota_error') and not record.get('correct'):
                    stop[agent] = 'quota'
                    print(f'{agent}: quota/limit error detected in {run_id}; stopping this agent', flush=True)
                    return
    lanes = [threading.Thread(target=lane, args=(x,)) for x in a.agents.split(',')]
    [t.start() for t in lanes]
    [t.join() for t in lanes]
    print('stopped:', stop or 'none')


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('up')
    sub.add_parser('down')
    sub.add_parser('verify')
    pr = sub.add_parser('probe')
    pr.add_argument('--agents', default=','.join(AGENTS))
    pr.add_argument('--force', action='store_true')
    r = sub.add_parser('run')
    r.add_argument('--phase', required=True)
    r.add_argument('--reps', type=int, default=1)
    r.add_argument('--first-rep', type=int, default=1)
    r.add_argument('--agents', default=','.join(AGENTS))
    r.add_argument('--configs', default='')
    r.add_argument('--scenarios', default='')
    a = ap.parse_args()
    RUN.mkdir(mode=0o700, exist_ok=True)
    RESULTS.mkdir(mode=0o700, exist_ok=True)
    dict(up=cmd_up, down=cmd_down, verify=cmd_verify, probe=cmd_probe, run=cmd_run)[a.cmd](a)


if __name__ == '__main__':
    main()
