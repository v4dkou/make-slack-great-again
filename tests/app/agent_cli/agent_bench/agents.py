"""How each agent harness is launched and how its transcript is turned into numbers.

Nothing here reads or copies a credential: every harness uses the operator's existing login in
place. A transcript is a list of (arrival time in seconds since process start, stdout line).
"""
import json
import os
import shutil
from pathlib import Path

REAL_HOME = os.environ.get('BENCH_REAL_HOME') or os.path.expanduser('~')


def _need(name, hint):
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'set {name}: {hint}')
    return value


def _tool(name):
    return os.environ.get(f'BENCH_{name.upper()}_BIN') or shutil.which(name) or name


CLAUDE, CODEX, OMP = _tool('claude'), _tool('codex'), _tool('omp')
# cli and cli2: before and after the speed fixes. fj, fc, fv: the fixed CLI printing JSON, JSON with selected
# fields, and CSV where cli2 prints lines (the output-format comparison). Everything else is an MCP configuration.
CLI_CONFIGS = ('cli', 'cli2', 'fj', 'fc', 'fv')
# The models the published result sets were measured with; the environment can name others.
OMP_MODEL = os.environ.get('BENCH_OMP_MODEL', 'databricks/system.ai.deepseek-v4-1-flash-1017')
CODEX_MODEL = os.environ.get('BENCH_CODEX_MODEL', 'gpt-6.2-sol')
CODEX_EFFORT = os.environ.get('BENCH_CODEX_EFFORT', 'high')
# Every skill installed for Codex is switched off for the run, whatever it is called.
CODEX_USER_SKILLS = sorted(p.parent.name for p in Path(REAL_HOME, '.codex/skills').glob('*/SKILL.md'))
OMP_OTHER_PROVIDERS = ['agents-md', 'claude-md', 'vscode', 'cline', 'ssh-json', 'mcp-json', 'agents', 'windsurf', 'claude-plugins',
                       'claude', 'cursor', 'codex', 'gemini', 'opencode', 'github', 'agent-plugins', 'omp-plugins']


def base_env(ctx):
    """Environment every agent process gets: a PATH without the operator's msga-slack, and an empty runtime dir so
    that nothing can find the operator's running desktop through XDG_RUNTIME_DIR."""
    path = [ctx['toolbin'], '/usr/bin', '/bin']
    if ctx['config'] in CLI_CONFIGS:
        path.insert(0, ctx['clibin'])
    env = {k: v for k, v in os.environ.items() if k in ('LANG', 'LC_ALL', 'TERM', 'USER', 'LOGNAME', 'SHELL', 'TZ')}
    env.update(HOME=REAL_HOME, PATH=':'.join(path), XDG_RUNTIME_DIR=ctx['empty_runtime'], MSGA_SSH_HOST='')
    return env


def claude(ctx, prompt):
    cmd = [CLAUDE, '-p', '--setting-sources', 'project', '--strict-mcp-config', '--no-session-persistence',
           '--output-format', 'stream-json', '--verbose', '--tools', 'Bash,Read,Skill,ToolSearch', '--permission-mode', 'dontAsk']
    # Built-in tools are limited to these four. Bash is allowed as a whole: a per-command allowlist was tried in the
    # smoke pass and refused loops and redirections around msga-slack, which cost the CLI extra round trips.
    allowed = ['Read', 'Skill', 'ToolSearch', 'Bash']
    if ctx['config'] not in CLI_CONFIGS:
        cmd += ['--mcp-config', ctx['claude_mcp_json']]
        allowed.append('mcp__msga__*')
    if ctx['skill_dir']:
        cmd += ['--plugin-dir', ctx['claude_plugin']]
    cmd += ['--allowedTools', *allowed, '--', prompt]
    return cmd, base_env(ctx)


def codex(ctx, prompt):
    skills = ','.join('{path="%s/.codex/skills/%s/SKILL.md",enabled=false}' % (REAL_HOME, s) for s in CODEX_USER_SKILLS)
    cmd = [CODEX, 'exec', '--json', '--ephemeral', '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check',
           '-s', 'workspace-write', '-c', 'sandbox_workspace_write.network_access=true', '-m', CODEX_MODEL,
           '-c', f'model_reasoning_effort="{CODEX_EFFORT}"', '--disable', 'apps', '--disable', 'plugins',
           '-c', f'skills.config=[{skills}]']
    env = base_env(ctx)
    # HOME is a per-configuration directory that holds only the benchmark skill (if any); the login stays in CODEX_HOME.
    env.update(HOME=ctx['codex_home'], CODEX_HOME=f'{REAL_HOME}/.codex')
    if ctx['config'] not in CLI_CONFIGS:
        cmd += ['-c', f'mcp_servers.msga.url="{ctx["mcp_url"]}"', '-c', 'mcp_servers.msga.bearer_token_env_var="MSGA_FIXTURE_MCP_BEARER"']
        env['MSGA_FIXTURE_MCP_BEARER'] = ctx['mcp_token']
    # The CLI keeps a private request directory in the desktop's cache; Codex's sandbox must be allowed to write there
    # or every live msga-slack command fails ("local-command-directory-must-be-private"). Given in all configurations.
    cmd += ['--add-dir', ctx['stack'] + '/home', '--add-dir', ctx['stack'] + '/run', '-C', ctx['cwd'], prompt]
    return cmd, env


def omp(ctx, prompt):
    cmd = [OMP, '-p', '--mode', 'json', '--no-session', '--model', OMP_MODEL, '--tools', 'read,bash', '--no-rules',
           '--no-extensions', '--no-lsp', '--no-title', '--config', ctx['omp_overlay'], '--cwd', ctx['cwd'], prompt]
    return cmd, base_env(ctx)


def omp_overlay(skill_dir):
    lines = ['skills:', '  enabled: true', '  enableCodexUser: false', '  enableClaudeUser: false', '  enableClaudeProject: false',
             '  enablePiUser: false', '  enablePiProject: false', '  enableAgentsUser: false', '  enableAgentsProject: false',
             '  customDirectories: [%s]' % (json.dumps(skill_dir) if skill_dir else ''),
             'memory:', '  backend: "off"', 'disabledProviders: [%s]' % ', '.join(OMP_OTHER_PROVIDERS)]
    return '\n'.join(lines) + '\n'


BUILDERS = dict(claude=claude, codex=codex, omp=omp)


# ── transcript parsing ───────────────────────────────────────────────────────
def _text_len(content):
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content.encode())
    if isinstance(content, list):
        return sum(_text_len(c.get('text') if isinstance(c, dict) and 'text' in c else (c if isinstance(c, str) else json.dumps(c)))
                   for c in content)
    return len(json.dumps(content).encode())


def _union(intervals):
    total, end = 0.0, None
    for a, b in sorted(intervals):
        if end is None or a > end:
            total += b - a
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def _result(model=None, final=None, turns=None, calls=None, tokens=None, result_bytes=0, intervals=(), extra=None, first=None,
            span=(None, None), first_request=None, skill_loaded=None):
    names = {}
    for n in calls or []:
        names[n] = names.get(n, 0) + 1
    return dict(model=model, final_text=final, model_turns=turns, tool_calls=len(calls or []), tool_calls_by_name=names,
                tokens=tokens or {}, tool_result_bytes=result_bytes, tool_time_s=round(_union(intervals), 3),
                first_event_s=first, harness=extra or {},
                # prompt tokens of the first model request (cached ones included): what the harness sends before any
                # tool has run, i.e. its own prompt plus whatever part of the interface it loads up front
                first_request_input_tokens=first_request, skill_loaded=skill_loaded,
                # from the harness's own "session ready" event to its "finished" event: wall time without harness start-up and exit
                agent_start_s=span[0], active_s=(round(span[1] - span[0], 3) if None not in span else None))


def parse_claude(lines):
    model = final = None
    seen, calls, started, intervals = {}, [], {}, []
    result_bytes = 0
    extra = {}
    first = lines[0][0] if lines else None
    init = {}
    span = [None, None]
    for t, line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind = d.get('type')
        if kind == 'system' and d.get('subtype') == 'init':
            span[0] = t
            model = d.get('model')
            init = dict(tools=d.get('tools'), skills=d.get('skills'), mcp_servers=d.get('mcp_servers'),
                        plugins=[p.get('name') for p in d.get('plugins', [])], version=d.get('claude_code_version'))
        elif kind == 'assistant':
            m = d['message']
            seen[m['id']] = m.get('usage', {})
            for c in m.get('content', []):
                if c.get('type') == 'tool_use' and c['id'] not in started:
                    started[c['id']] = t
                    calls.append(c['name'])
        elif kind == 'user':
            content = d['message'].get('content')
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get('type') == 'tool_result':
                    result_bytes += _text_len(c.get('content'))
                    if c.get('tool_use_id') in started:
                        intervals.append((started[c['tool_use_id']], t))
        elif kind == 'result':
            span[1] = t
            final = d.get('result')
            extra = dict(duration_ms=d.get('duration_ms'), duration_api_ms=d.get('duration_api_ms'), num_turns=d.get('num_turns'),
                         is_error=d.get('is_error'), subtype=d.get('subtype'), permission_denials=len(d.get('permission_denials') or []),
                         total_cost_usd=d.get('total_cost_usd'), usage=d.get('usage', {}))
    u = extra.get('usage') or {}
    if u:
        fresh, cached = u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0), u.get('cache_read_input_tokens', 0)
        out = u.get('output_tokens', 0)
    else:  # no result event (timeout): sum what the per-message usage shows
        fresh = sum(x.get('input_tokens', 0) + x.get('cache_creation_input_tokens', 0) for x in seen.values())
        cached = sum(x.get('cache_read_input_tokens', 0) for x in seen.values())
        out = sum(x.get('output_tokens', 0) for x in seen.values())
    extra.pop('usage', None)
    extra['init'] = init
    tokens = dict(input_total=fresh + cached, input_cached=cached, input_uncached=fresh, output=out)
    first_usage = next(iter(seen.values()), None)
    first_request = (first_usage.get('input_tokens', 0) + first_usage.get('cache_creation_input_tokens', 0) +
                     first_usage.get('cache_read_input_tokens', 0)) if first_usage else None
    return _result(model, final, len(seen), calls, tokens, result_bytes, intervals, extra, first, span, first_request,
                   'Skill' in calls)


def parse_codex(lines):
    final = None
    calls, started, intervals = [], {}, []
    result_bytes = 0
    usage, errors = {}, []
    skill_loaded = False
    span = [None, None]
    first = lines[0][0] if lines else None
    for t, line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind, item = d.get('type'), d.get('item') or {}
        if kind == 'turn.started' and span[0] is None:
            span[0] = t
        elif kind == 'item.started':
            started[item.get('id')] = t
        elif kind == 'item.completed':
            it = item.get('type')
            if it == 'agent_message':
                final = item.get('text')
            elif it in ('command_execution', 'mcp_tool_call', 'web_search', 'file_change', 'patch_apply'):
                calls.append('shell' if it == 'command_execution' else
                             ('mcp:' + str(item.get('tool')) if it == 'mcp_tool_call' else it))
                if it == 'command_execution':
                    result_bytes += len((item.get('aggregated_output') or '').encode())
                    skill_loaded |= 'SKILL.md' in (item.get('command') or '')
                elif it == 'mcp_tool_call':
                    result_bytes += _text_len((item.get('result') or {}).get('content'))
                    if item.get('error'):
                        result_bytes += _text_len(item.get('error'))
                if item.get('id') in started:
                    intervals.append((started[item['id']], t))
            elif it == 'error':
                errors.append(str(item.get('message'))[:300])
        elif kind == 'turn.completed':
            span[1] = t
            for k, v in (d.get('usage') or {}).items():
                usage[k] = usage.get(k, 0) + v
        elif kind in ('error', 'turn.failed'):
            errors.append(json.dumps(d)[:300])
    tokens = {}
    if usage:
        total, cached = usage.get('input_tokens', 0), usage.get('cached_input_tokens', 0)
        tokens = dict(input_total=total, input_cached=cached, input_uncached=total - cached, output=usage.get('output_tokens', 0),
                      reasoning=usage.get('reasoning_output_tokens', 0))
    out = _result(f'{CODEX_MODEL} (reasoning effort {CODEX_EFFORT})', final, None, calls, tokens, result_bytes, intervals,
                  dict(errors=errors), first, span, None, skill_loaded)
    # `codex exec --json` writes an item's "started" and "completed" lines together, so arrival times say nothing
    # about how long a tool call took: not derivable for this harness.
    out['tool_time_s'] = None
    return out


def parse_omp(lines):
    model = final = None
    calls, started, intervals = [], {}, []
    result_bytes = turns = 0
    tok = dict(input_total=0, input_cached=0, input_uncached=0, output=0, reasoning=0)
    first = lines[0][0] if lines else None
    errors = []
    span = [None, None]
    first_request, skill_loaded = None, False
    for t, line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind = d.get('type')
        if kind == 'agent_start' and span[0] is None:
            span[0] = t
        elif kind == 'agent_end':
            span[1] = t
        if kind == 'message_end' and d.get('message', {}).get('role') == 'assistant':
            m = d['message']
            turns += 1
            model = f"{m.get('provider')}/{m.get('model')}"
            u = m.get('usage') or {}
            fresh, cached = u.get('input', 0) + u.get('cacheWrite', 0), u.get('cacheRead', 0)
            if first_request is None:
                first_request = fresh + cached
            tok['input_total'] += fresh + cached
            tok['input_cached'] += cached
            tok['input_uncached'] += fresh
            tok['output'] += u.get('output', 0)
            tok['reasoning'] += u.get('reasoningTokens', 0)
            text = ''.join(c.get('text', '') for c in m.get('content', []) if c.get('type') == 'text')
            if text.strip():
                final = text
            if m.get('stopReason') == 'error' or m.get('errorMessage'):
                errors.append(str(m.get('errorMessage'))[:300])
        elif kind == 'tool_execution_start':
            started[d.get('toolCallId')] = t
            name = d.get('toolName')
            path = str((d.get('args') or {}).get('path', ''))
            skill_loaded |= path.startswith('skill://')
            if path.startswith('xd://'):  # omp reaches MCP tools through its device paths
                name = 'mcp:' + path[5:].replace('mcp__msga_', '')
            calls.append(name)
        elif kind == 'tool_execution_end':
            result_bytes += _text_len((d.get('result') or {}).get('content'))
            if d.get('toolCallId') in started:
                intervals.append((started[d['toolCallId']], t))
    return _result(model, final, turns, calls, tok, result_bytes, intervals, dict(errors=errors), first, span, first_request,
                   skill_loaded)


PARSERS = dict(claude=parse_claude, codex=parse_codex, omp=parse_omp)


def audit(lines):
    """Flags for the isolation audit: any tool input that names the operator's own MSGA or its real runtime dir."""
    flags = []
    for _, line in lines:
        low = line.lower()
        for needle in (f'{REAL_HOME}/.local/bin/msga', f'/run/user/{os.getuid()}/plat-msga', f'{REAL_HOME}/.config/msga',
                       f'{REAL_HOME}/.cache/msga'):
            if needle in low:
                flags.append(needle)
    return sorted(set(flags))


def load_transcript(raw_dir, run_id):
    out = Path(raw_dir) / f'{run_id}.stdout'
    times = Path(raw_dir) / f'{run_id}.times'
    if not out.exists():
        return []
    lines = out.read_text(errors='replace').splitlines()
    ts = [float(x) for x in times.read_text().split()] if times.exists() else []
    return [(ts[i] if i < len(ts) else 0.0, line) for i, line in enumerate(lines)]


def interface_use(agent, lines):
    """How the agent drove the interface, counted from tool inputs: msga-slack invocations and how many were piped
    into a filter, asked for --help or used the session mode; MCP calls and how many passed the `fields` trimming option."""
    out = dict(cli_commands=0, cli_piped=0, cli_help=0, cli_session=0, cli_live=0, mcp_calls=0, mcp_with_fields=0, mcp_errors=0)
    shell, mcp = [], []
    for _, line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        kind = d.get('type')
        if agent == 'claude' and kind == 'assistant':
            for c in d['message'].get('content', []):
                if c.get('type') == 'tool_use':
                    if c['name'] == 'Bash':
                        shell.append(c['input'].get('command', ''))
                    elif c['name'].startswith('mcp__msga__'):
                        mcp.append(c.get('input') or {})
        elif agent == 'claude' and kind == 'user':
            content = d['message'].get('content')
            for c in content if isinstance(content, list) else []:
                if isinstance(c, dict) and c.get('type') == 'tool_result' and c.get('is_error'):
                    out['mcp_errors'] += 1  # any failed tool call (shell or MCP)
        elif agent == 'codex' and kind == 'item.completed':
            item = d.get('item') or {}
            if item.get('type') == 'command_execution':
                shell.append(item.get('command', ''))
                out['mcp_errors'] += item.get('exit_code') not in (0, None)
            elif item.get('type') == 'mcp_tool_call':
                mcp.append(item.get('arguments') or {})
                out['mcp_errors'] += bool(item.get('error')) or bool((item.get('result') or {}).get('is_error'))
        elif agent == 'omp' and kind == 'tool_execution_start':
            args = d.get('args') or {}
            if d.get('toolName') == 'bash':
                shell.append(args.get('command', ''))
            elif str(args.get('path', '')).startswith('xd://mcp__msga'):
                try:
                    mcp.append(json.loads(args.get('content') or '{}'))
                except ValueError:
                    mcp.append({})
        elif agent == 'omp' and kind == 'tool_execution_end':
            out['mcp_errors'] += bool((d.get('result') or {}).get('isError')) or bool(d.get('isError'))
    for command in shell:
        if 'msga-slack' not in command:
            continue
        out['cli_commands'] += 1
        out['cli_piped'] += '|' in command
        out['cli_help'] += '--help' in command
        out['cli_session'] += 'msga-slack session' in command
        out['cli_live'] += '--live' in command
    out['mcp_calls'] = len(mcp)
    out['mcp_with_fields'] = sum(1 for m in mcp if isinstance(m, dict) and m.get('fields'))
    out['failed_tool_calls'] = out.pop('mcp_errors')
    return out
