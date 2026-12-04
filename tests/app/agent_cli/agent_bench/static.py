#!/usr/bin/env python3
"""Static context each interface costs, measured without any agent.

Run with tiktoken available, e.g.  uv run --no-project --with tiktoken python static.py
Needs the stacks of `bench.py up` (it asks the live fixture MCP servers for tools/list).
Writes $BENCH_RESULTS/static.json.
"""
import json
import platform
import re
import subprocess
import time
from pathlib import Path

import tiktoken

import bench
import agents

enc = tiktoken.get_encoding('o200k_base')


def size(text):
    if isinstance(text, bytes):
        text = text.decode()
    return dict(bytes=len(text.encode()), tokens=len(enc.encode(text)))


def skill(path):
    text = Path(path, 'SKILL.md').read_text()
    m = re.match(r'---\n(.*?)\n---\n', text, re.S)
    front = m[1] if m else ''
    desc = re.search(r'^description:\s*(.*)$', front, re.M)
    return dict(path=str(path), whole_file=size(text), description_only=size(desc[1] if desc else ''),
                body_without_front_matter=size(text[m.end():] if m else text))


def tools_list(url, token):
    doc, raw_len = bench.mcp_call(url, token, 'tools/list')
    tools = doc['result']['tools']
    compact = json.dumps(doc['result'], separators=(',', ':'), ensure_ascii=False)
    return dict(tool_count=len(tools), tool_names=[t['name'] for t in tools], http_body_bytes=raw_len,
                result_json=size(compact),
                largest_tools=sorted(((t['name'], len(json.dumps(t, separators=(',', ':')))) for t in tools), key=lambda x: -x[1])[:3])


def main():
    state = bench.load_state()
    token = Path(state['token_file']).read_text()
    out = dict(tokenizer=f'tiktoken {tiktoken.__version__} o200k_base',
               note='tools/list is taken from the benchmark stacks: read tools plus attachment_get_data (attachment gate '
                    'open for one channel), every write gate off.')
    out['cli_skill'] = skill(bench.SKILLS['cli'])
    if 'cli2' in bench.CONFIGS:
        out['cli2_skill'] = skill(bench.SKILLS['cli2'])
    out['mcp_skill'] = skill(bench.SKILLS['mcpc'])
    out['mcp_tools_list_default'] = tools_list(state['stacks']['claude-mcp']['mcp_url'], token)
    out['mcp_tools_list_compact'] = tools_list(state['stacks']['claude-mcpc']['mcp_url'], token)
    def cli(config, *args):  # under the same filesystem mask as every agent run
        ctx = bench.context(state, 'claude', config, bench.RUN / 'w')
        r = subprocess.run(bench.mask() + ['msga-slack', *args], env=agents.base_env(ctx), capture_output=True, text=True, timeout=30)
        return r.stdout + r.stderr

    for config in [c for c in bench.CONFIGS if bench.is_cli(c)]:
        out[f'{config}_help_on_demand'] = {' '.join(args): size(cli(config, *args)) for args in
                                           (['--help'], ['read', '--help'], ['search', '--help'], ['files', 'download', '--help'])}

    # The same messages through each interface: the newest 20 of one channel over the last 30 days.
    same = {}
    old = json.loads(cli('cli', 'read', '#releases', '--live', '--since', time.strftime('%Y-%m-%d', time.gmtime(time.time() - 30 * 86400)),
                         '--limit', '20'))
    ids = sorted(m['ts'] for m in old['messages'])
    same['CLI first measured, JSON (`read --live --limit 20`)'] = (json.dumps(old, separators=(',', ':'), ensure_ascii=False), ids)
    if 'cli2' in bench.CONFIGS:
        text = cli('cli2', 'read', '#releases', '--since', '30d', '--limit', '20')
        same['CLI with fixes, lines (`read --limit 20`)'] = (text, sorted(l.split('\t')[0] for l in text.splitlines()[2:] if not l.startswith('#')))
    for label, extra in (('MCP CSV, default fields (`conversations_history`, limit 20)', {}),
                         ('MCP CSV, `fields: "compact"`', {'fields': 'compact'})):
        doc, _ = bench.mcp_call(state['stacks']['claude-mcp']['mcp_url'], token, 'tools/call',
                                dict(name='conversations_history', arguments=dict(channel_id='#releases', limit='20', **extra)))
        text = doc['result']['content'][0]['text']
        same[label] = (text, sorted(row.split(',')[0] for row in text.strip().splitlines()[1:] if row[:1].isdigit()))
    out['same_messages'] = dict(sizes={k: size(v[0]) for k, v in same.items()},
                                message_ids_equal={k: v[1] == ids for k, v in same.items()}, messages=len(ids))

    def sh(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
        except Exception as e:
            return repr(e)
    cpu = re.search(r'model name\s*:\s*(.*)', Path('/proc/cpuinfo').read_text())
    out['machine'] = dict(cpu=cpu[1] if cpu else '', logical_cpus=len(re.findall(r'^processor', Path('/proc/cpuinfo').read_text(), re.M)),
                          ram_kib=int(re.search(r'MemTotal:\s+(\d+)', Path('/proc/meminfo').read_text())[1]),
                          kernel=platform.release(), distro=sh('sh', '-c', '. /etc/os-release; echo "$PRETTY_NAME"'),
                          python=platform.python_version(), sway=sh('sway', '--version'), socat=sh('sh', '-c', 'socat -V | sed -n 2p'),
                          bwrap=sh('bwrap', '--version'))
    out['agents'] = dict(claude=sh(agents.CLAUDE, '--version'), codex=sh(agents.CODEX, '--version'), omp=sh(agents.OMP, '--version'))
    out['binaries'] = {p.name: sh('sha256sum', str(p)).split()[0] for p in sorted(bench.BIN.iterdir())}
    (bench.RESULTS / 'static.json').write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k not in ('machine', 'binaries')}, indent=1))


if __name__ == '__main__':
    main()
