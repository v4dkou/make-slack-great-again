#!/usr/bin/env python3
"""Build summary.md and summary.json from the per-run JSON files. Every number comes from runs/*.json,
static.json, stacks.json or probes/*.json in $BENCH_RESULTS; nothing is typed in by hand.

  report.py [--phase measured] [--reparse]

--reparse recomputes the transcript-derived fields of each run from raw/ before reporting.
"""
import argparse
import json
import os
import statistics
import subprocess
from pathlib import Path

import agents
import check
import fixture_data as fd

RESULTS = Path(agents._need('BENCH_RESULTS', 'the directory the runs were recorded in'))
HERE = Path(__file__).resolve().parent
AGENT_NAMES = dict(claude='Claude Code', codex='Codex CLI', omp='OMP')
CONFIG_NAMES = dict(cli='CLI + msga-slack skill, as first measured', cli2='CLI + msga-slack skill, with the speed fixes', mcp='MCP, default schemas', mcpc='MCP, compact schemas + msga-mcp skill')
ORDER_A, ORDER_C = ['claude', 'codex', 'omp'], ['cli', 'cli2', 'mcp', 'mcpc']


CAVEATS = [
    'Each cell has few runs. Medians are shown with the full min–max range; no significance test was done. Where the ranges '
    'of two cells overlap, these runs do not show which is faster.',
    'Every desktop starts with an empty message cache and live reads do not fill it, so the CLI\'s cache-first path '
    '(`read`/`search` without `--live`) had nothing to return. A desktop that has been in use would answer some reads from cache.',
    'MCP requests cross two `socat` hops (namespace boundary); `msga-slack` is started through an `sh` + `env -i` wrapper. '
    'Both overheads are measured in "Cost of one call without an agent" and are milliseconds per call.',
    'The fake Slack answers on loopback in well under a millisecond and its search is a plain all-words match. Real Slack '
    'latency and search ranking are not represented, so the share of time spent inside tools is lower than in real use.',
    'Claude Code: MCP tool schemas are loaded on demand through its ToolSearch tool (its default behaviour), so the size of '
    '`tools/list` is not paid up front. Built-in skills and system prompt of Claude Code stay in context. Bash is allowed '
    'without a per-command list.',
    'Codex: the user-level `AGENTS.md`, if there is one, and the built-in system skills stay in '
    'context; model and reasoning effort are passed explicitly. Codex reports neither '
    'model turns nor per-request usage, and emits the start and end of a tool call together, so tool time is not available.',
    'OMP: the user-level `AGENTS.md`, if there is one, stays in context; OMP runs with its real HOME (its provider key '
    'lives there) under the filesystem mask; its approval mode is its default (no prompts); in MCP configurations the working '
    'directory holds `.omp/mcp.json`. OMP start-up and exit take from seconds to tens of seconds, independent of the interface.',
    'Wall time includes harness start-up and exit. Claude Code and OMP sometimes stay alive 10–30 s after printing the final '
    'answer; the "active" columns leave that out.',
    'The MCP `conversations_replies` tool defaults to the last day; the CLI `read` and `search` need `--live` on an empty cache. '
    'Both are real behaviours of the two heads and agents had to discover them.',
    'Attachment download is granted for one channel on both sides. All write gates are off, and the fake Slack refuses writes.',
]


def med(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def fmt(v, digits=1):
    if v is None:
        return 'n/a'
    if isinstance(v, float) and digits:
        return f'{v:.{digits}f}'
    return f'{int(round(v)):,}'


def spread(values, digits=1):
    values = [v for v in values if v is not None]
    if not values:
        return 'n/a'
    return f'{fmt(statistics.median(values), digits)} ({fmt(min(values), digits)}–{fmt(max(values), digits)})'


def git(path, *args):
    try:
        return subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--phase', default='measured')
    ap.add_argument('--reparse', action='store_true')
    a = ap.parse_args()
    runs = []
    for f in sorted((RESULTS / 'runs').glob(f'{a.phase}-*.json')):
        r = json.loads(f.read_text())
        if a.reparse and r.get('wall_s') is not None:
            lines = agents.load_transcript(RESULTS / 'raw', r['run_id'])
            parsed = agents.PARSERS[r['agent']](lines)
            final = parsed.pop('final_text')
            r.update(parsed)
            r['interface_use'] = agents.interface_use(r['agent'], lines)
            ok, value, detail = check.check(r['scenario'], final, fd.build(r['anchor'])['expected'])
            if r.get('timed_out'):
                ok, detail = False, 'timeout'
            r.update(correct=bool(ok), answer=value, check_detail=detail,
                     non_tool_time_s=(round(r['wall_s'] - r['tool_time_s'], 3) if r['tool_time_s'] is not None else None))
            f.write_text(json.dumps(r, indent=1))
        runs.append(r)
    static = json.loads((RESULTS / 'static.json').read_text()) if (RESULTS / 'static.json').exists() else {}
    stacks = json.loads((RESULTS / 'stacks.json').read_text()) if (RESULTS / 'stacks.json').exists() else {}
    cells = {}
    for r in runs:
        cells.setdefault((r['scenario'], r['agent'], r['config']), []).append(r)

    out = []
    w = out.append
    done = [r for r in runs if r.get('wall_s') is not None]
    loads = [r['load_start'][0] for r in runs] + [r['load_end'][0] for r in done if r.get('load_end')]
    w(f'# Agent benchmark: msga-slack CLI (PR #227) against the in-app MCP server (PR #219)\n')
    w(f'Phase `{a.phase}`: {len(runs)} runs recorded, first started {min((r["started_at"] for r in runs), default="n/a")}, '
      f'last started {max((r["started_at"] for r in runs), default="n/a")} (UTC).\n')
    w('## What was run\n')
    w(f'- CLI side: PR #227 at `bbd5cd055af809193a864ce7e975da039cbcd92d` (desktop `msga-cli-bbd5cd0`, client `msga-slack-bbd5cd0`, '
      f'skill `docs/skills/msga-slack`).')
    w(f'- MCP side: PR #219 at `cca509c5730ea8df0c4e21aea44b73642da6f1e5` (desktop `msga-mcp-cca509c`, built here with `-DMSGA_MCP=ON`, '
      f'skill `docs/skills/msga-mcp` in the compact configuration only).')
    w(f'- Benchmark code: `{git(HERE, "rev-parse", "HEAD")}` on branch `{git(HERE, "rev-parse", "--abbrev-ref", "HEAD")}`.')
    for name, sha in (static.get('binaries') or {}).items():
        w(f'- `{name}` sha256 `{sha}`')
    m = static.get('machine') or {}
    w(f'- Machine: {m.get("cpu")}, {m.get("logical_cpus")} logical CPUs, {fmt((m.get("ram_kib") or 0) / 1048576)} GiB RAM, '
      f'Linux {m.get("kernel")}, {m.get("distro")}; {m.get("sway")}.')
    ag = static.get('agents') or {}
    models = {}
    for r in done:
        if r.get('model'):
            models.setdefault(r['agent'], set()).add(r['model'])
    for agent in ORDER_A:
        w(f'- {AGENT_NAMES[agent]}: `{ag.get(agent)}`, model as reported in the run output: '
          f'{", ".join("`" + x + "`" for x in sorted(models.get(agent, []))) or "n/a"}.')
    if loads:
        w(f'- 1-minute load average sampled at the start and end of every run: median {fmt(statistics.median(loads))}, '
          f'min {fmt(min(loads))}, max {fmt(max(loads))}.')
    w(f'- Fixture: {stacks.get("world", "n/a")} synthetic messages, anchor {stacks.get("anchor")} (Unix time), generator seed {fd.SEED}.')
    w('')
    w('Input tokens are the sum over all model requests of a run as the harness reports them, cached tokens included; '
      '"uncached" is the part not served from the prompt cache. Wall time is from process start to process exit. '
      'A wrong, missing or timed-out answer counts as a failure and stays in every statistic.\n')

    summary = {}
    tally = []  # (CLI build, MCP configuration, difference of wall medians, ranges overlap)
    for scenario in fd.SCENARIOS:
        w(f'## {fd.SCENARIOS[scenario]["title"]}\n')
        w(f'Prompt (identical for every configuration): "{fd.SCENARIOS[scenario]["prompt"]}"\n')
        w('| Agent | Configuration | Success | Wall s, median (min–max) | Tool calls, median | Input tokens, median | Output tokens, median |')
        w('|---|---|---:|---:|---:|---:|---:|')
        for agent in ORDER_A:
            for config in ORDER_C:
                rs = cells.get((scenario, agent, config), [])
                if not rs:
                    w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | 0/0 | no runs | | | |')
                    continue
                d = [r for r in rs if r.get('wall_s') is not None]
                ok = sum(bool(r.get('correct')) for r in rs)
                row = dict(n=len(rs), ok=ok, wall=[r['wall_s'] for r in d], calls=[r['tool_calls'] for r in d],
                           input=[r['tokens'].get('input_total') for r in d], output=[r['tokens'].get('output') for r in d],
                           uncached=[r['tokens'].get('input_uncached') for r in d], turns=[r.get('model_turns') for r in d],
                           bytes=[r['tool_result_bytes'] for r in d], tool_time=[r['tool_time_s'] for r in d],
                           active=[r.get('active_s') for r in d],
                           other=[r.get('non_tool_time_s') for r in d], slack=[r['slack_api']['calls'] for r in d],
                           wall_ok=[r['wall_s'] for r in d if r.get('correct')])
                summary[f'{scenario}/{agent}/{config}'] = {k: (v if not isinstance(v, list) else dict(
                    median=med(v), min=min([x for x in v if x is not None], default=None),
                    max=max([x for x in v if x is not None], default=None), n=len([x for x in v if x is not None]))) for k, v in row.items()}
                w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | {ok}/{len(rs)} | {spread(row["wall"])} | {fmt(med(row["calls"]), 1)} | '
                  f'{fmt(med(row["input"]), 0)} | {fmt(med(row["output"]), 0)} |')
        w('')
        w('| Agent | Configuration | Active s (harness ready → finished), median (min–max) | Model turns, median | '
          'Uncached input tokens, median | Tool-result bytes, median | Time inside tool calls s, median | '
          'Rest of wall time s, median | Slack API requests by the desktop, median | Wall s of correct runs, median (n) |')
        w('|---|---|---:|---:|---:|---:|---:|---:|---:|---:|')
        for agent in ORDER_A:
            for config in ORDER_C:
                s = summary.get(f'{scenario}/{agent}/{config}')
                if not s:
                    continue
                act = s['active']
                act_text = 'n/a' if act['median'] is None else f'{act["median"]:.1f} ({act["min"]:.1f}–{act["max"]:.1f})'
                w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | {act_text} | {fmt(s["turns"]["median"], 1)} | {fmt(s["uncached"]["median"], 0)} | '
                  f'{fmt(s["bytes"]["median"], 0)} | {fmt(s["tool_time"]["median"], 2)} | {fmt(s["other"]["median"], 1)} | '
                  f'{fmt(s["slack"]["median"], 1)} | {fmt(s["wall_ok"]["median"], 1)} ({s["wall_ok"]["n"]}) |')
        w('')
        w('Each CLI build against each MCP configuration, difference of medians in seconds (negative = CLI faster). "Wall" is '
          'process start to exit. "Active" is from the harness reporting itself ready to it reporting the final answer, so it '
          'leaves out harness start-up and exit. "overlap" means the min–max ranges of the two cells overlap, so these runs do '
          'not separate the two.\n')
        w('| Agent | CLI build | Wall: CLI − MCP default | Wall: CLI − MCP compact | Active: CLI − MCP default | Active: CLI − MCP compact |')
        w('|---|---|---:|---:|---:|---:|')
        for agent in ORDER_A:
            for side in ('cli', 'cli2'):
                c = summary.get(f'{scenario}/{agent}/{side}')
                if not c:
                    continue
                parts = []
                for metric in ('wall', 'active'):
                    for other in ('mcp', 'mcpc'):
                        o = summary.get(f'{scenario}/{agent}/{other}')
                        if not o or c[metric]['median'] is None or o[metric]['median'] is None:
                            parts.append('n/a')
                            continue
                        diff = c[metric]['median'] - o[metric]['median']
                        overlap = c[metric]['min'] <= o[metric]['max'] and o[metric]['min'] <= c[metric]['max']
                        parts.append(f'{diff:+.1f} ({diff / o[metric]["median"] * 100:+.0f}%), {"overlap" if overlap else "separate"}')
                        if metric == 'wall':
                            tally.append((side, other, diff, overlap))
                w(f'| {AGENT_NAMES[agent]} | {"first measured" if side == "cli" else "with fixes"} | ' + ' | '.join(parts) + ' |')
        w('')

    w('## All comparisons at a glance (wall time)\n')
    w('Median seconds with min–max, one row per scenario and agent.\n')
    w('| Scenario | Agent | ' + ' | '.join(CONFIG_NAMES[c] for c in ORDER_C) + ' |')
    w('|---|---|' + '---:|' * len(ORDER_C))
    for scenario in fd.SCENARIOS:
        for agent in ORDER_A:
            cellsrow = []
            for config in ORDER_C:
                x = summary.get(f'{scenario}/{agent}/{config}')
                cellsrow.append('no runs' if not x or x['wall']['median'] is None else
                                f'{x["wall"]["median"]:.1f} ({x["wall"]["min"]:.1f}–{x["wall"]["max"]:.1f}), n={x["wall"]["n"]}')
            w(f'| {scenario} | {AGENT_NAMES[agent]} | ' + ' | '.join(cellsrow) + ' |')
    w('')
    w('| CLI build | Against | Comparisons | CLI median lower | of which ranges separate | MCP median lower | of which ranges separate |')
    w('|---|---|---:|---:|---:|---:|---:|')
    for side in ('cli', 'cli2'):
        for other in ('mcp', 'mcpc'):
            rows = [t for t in tally if t[0] == side and t[1] == other]
            if rows:
                w(f'| {"first measured" if side == "cli" else "with fixes"} | {CONFIG_NAMES[other]} | {len(rows)} | '
                  f'{sum(t[2] < 0 for t in rows)} | {sum(t[2] < 0 and not t[3] for t in rows)} | '
                  f'{sum(t[2] > 0 for t in rows)} | {sum(t[2] > 0 and not t[3] for t in rows)} |')
    w('')

    w('## Harness start-up and exit time (all scenarios pooled)\n')
    w('Start-up is process start to the harness\'s "ready" event; exit lag is from its "finished" event to process exit. '
      'Both are part of wall time and neither involves the Slack interface.\n')
    w('| Agent | Configuration | Start-up s, median (min–max) | Exit lag s, median (min–max) | Runs |')
    w('|---|---|---:|---:|---:|')
    for agent in ORDER_A:
        for config in ORDER_C:
            rs = [r for r in done if r['agent'] == agent and r['config'] == config and r.get('active_s') is not None]
            if rs:
                w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | {spread([r["agent_start_s"] for r in rs])} | '
                  f'{spread([r["wall_s"] - r["agent_start_s"] - r["active_s"] for r in rs])} | {len(rs)} |')
    w('')
    w('## How each harness loaded the interface (all scenarios pooled)\n')
    w('First-request input tokens are the prompt tokens of the first model request of a run, before any tool has run: the '
      'harness\'s own prompt plus whatever part of the Slack interface it puts in context up front. Codex does not report '
      'per-request usage. "Skill read" counts runs in which the agent opened the skill text (Claude Code: Skill tool; Codex: a '
      'shell command naming SKILL.md; OMP: a read of skill://). "Tool search" counts runs with at least one ToolSearch call '
      '(Claude Code only; it is how Claude Code loads MCP tool schemas on demand).\n')
    w('| Agent | Configuration | First-request input tokens, median (min–max) | Skill read, runs | Tool search, runs | Runs |')
    w('|---|---|---:|---:|---:|---:|')
    for agent in ORDER_A:
        for config in ORDER_C:
            rs = [r for r in done if r['agent'] == agent and r['config'] == config]
            if rs:
                w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | {spread([r.get("first_request_input_tokens") for r in rs], 0)} | '
                  f'{sum(bool(r.get("skill_loaded")) for r in rs)} | '
                  f'{sum("ToolSearch" in r["tool_calls_by_name"] for r in rs) if agent == "claude" else "n/a"} | {len(rs)} |')
    w('')

    if any('interface_use' in r for r in done):
        w('## How the agents drove each interface (all scenarios pooled, sums over runs)\n')
        w('Counted from tool inputs in the transcripts. "Piped" = the shell command that ran `msga-slack` also contained a pipe '
          '(for example into `jq`). "With fields" = the MCP call passed the `fields` option that trims result columns.\n')
        w('| Agent | Configuration | Shell commands running msga-slack | of which piped | with --help | with --live | '
          'using `session` | MCP tool calls | of which with `fields` | Failed tool calls | Runs |')
        w('|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
        for agent in ORDER_A:
            for config in ORDER_C:
                rs = [r for r in done if r['agent'] == agent and r['config'] == config and 'interface_use' in r]
                if rs:
                    t = {k: sum(r['interface_use'][k] for r in rs) for k in rs[0]['interface_use']}
                    w(f'| {AGENT_NAMES[agent]} | {CONFIG_NAMES[config]} | {t["cli_commands"]} | {t["cli_piped"]} | {t["cli_help"]} | '
                      f'{t["cli_live"]} | {t["cli_session"]} | {t["mcp_calls"]} | {t["mcp_with_fields"]} | {t["failed_tool_calls"]} | {len(rs)} |')
        w('')

    w('## Static context of each interface (measured without an agent)\n')
    if static:
        w(f'Tokenizer: {static["tokenizer"]}. {static["note"]}\n')
        w('| Item | Bytes | Tokens |')
        w('|---|---:|---:|')
        rows = [('CLI skill `msga-slack/SKILL.md` as first measured, whole file', static['cli_skill']['whole_file']),
                ('CLI skill as first measured, description line only (what a skill-aware harness lists up front)', static['cli_skill']['description_only'])]
        if static.get('cli2_skill'):
            rows += [('CLI skill with the speed fixes, whole file', static['cli2_skill']['whole_file']),
                     ('CLI skill with the speed fixes, description line only', static['cli2_skill']['description_only'])]
        rows += [
                ('MCP skill `msga-mcp/SKILL.md`, whole file', static['mcp_skill']['whole_file']),
                ('MCP skill, description line only', static['mcp_skill']['description_only']),
                (f'MCP `tools/list` result, default schemas ({static["mcp_tools_list_default"]["tool_count"]} tools)',
                 static['mcp_tools_list_default']['result_json']),
                (f'MCP `tools/list` result, compact schemas ({static["mcp_tools_list_compact"]["tool_count"]} tools)',
                 static['mcp_tools_list_compact']['result_json'])]
        rows += [(f'`msga-slack {k}` output, first measured (only if the agent asks)', v) for k, v in static['cli_help_on_demand'].items()]
        rows += [(f'`msga-slack {k}` output, with fixes (only if the agent asks)', v) for k, v in (static.get('cli2_help_on_demand') or {}).items()]
        rows += [(f'Same messages, {k}', v) for k, v in (static.get('same_messages') or {}).get('sizes', {}).items()]
        for name, v in rows:
            w(f'| {name} | {v["bytes"]:,} | {v["tokens"]:,} |')
        w('')
    oh = json.loads((RESULTS / 'overhead.json').read_text()) if (RESULTS / 'overhead.json').exists() else None
    if oh:
        w('## Cost of one call without an agent\n')
        w(f'{oh["note"]}. Load average when measured: {oh["loadavg"][0]}.\n')
        w('| Path | Median ms | p90 ms | Calls |')
        w('|---|---:|---:|---:|')
        for key, label in (('cli_direct', '`msga-slack workspaces`, binary started directly'),
                           ('cli_through_wrapper', '`msga-slack workspaces`, through the wrapper the agents use'),
                           ('mcp_list_workspaces_through_relay_new_connection_each', 'MCP `list_workspaces`, through the socat relay the agents use')):
            w(f'| {label} | {oh[key]["median_ms"]} | {oh[key]["p90_ms"]} | {oh[key]["n"]} |')
        w('')
    oc = json.loads((RESULTS / 'overhead-commands.json').read_text()) if (RESULTS / 'overhead-commands.json').exists() else None
    if oc:
        w('## Cost of typical read commands without an agent\n')
        w(f'{oc["note"]}. Starting the mask alone costs {oc["mask_alone"]["median_ms"]} ms (median), included in the CLI rows. '
          f'Load average when measured: {oc["loadavg"][0]:.1f}. The two sides do not return the same rows for the same limit, '
          f'so compare the times, not the bytes.\n')
        w('| Interface | Command | Median ms (min–max) | Result bytes | Calls |')
        w('|---|---|---:|---:|---:|')
        for side, label in (('cli', 'CLI'), ('mcp_default', 'MCP')):
            for k, v in oc[side].items():
                w(f'| {label} | `{k}` | {v["median_ms"]} ({v["min_ms"]}–{v["max_ms"]}) | {v["result_bytes"]:,} | {v["n"]} |')
        w('')
    w('## Failures and irregular runs\n')
    retried = [(r['run_id'], r['harness_start_failures_discarded']) for r in runs if r.get('harness_start_failures_discarded')]
    w(f'- Harness starts discarded and repeated because the harness failed before any model request: '
      f'{sum(n for _, n in retried)} ({", ".join(f"`{i}` ×{n}" for i, n in retried) or "none"}). The wall time of a run is that of the start that ran.')
    bad = [r for r in runs if not r.get('correct')]
    if not bad:
        w('- Wrong, missing or timed-out answers: none; every recorded run produced the seeded answer.')
    for r in bad:
        w(f'- `{r["run_id"]}`: {r.get("check_detail") or r.get("error")}; wall {r.get("wall_s")} s, exit {r.get("exit_code")}'
          f'{", TIMEOUT" if r.get("timed_out") else ""}{", quota/limit error" if r.get("quota_error") else ""}.')
    w('')
    w('## Runs per cell\n')
    w('| Scenario | ' + ' | '.join(f'{AGENT_NAMES[x]} {c}' for x in ORDER_A for c in ORDER_C) + ' |')
    w('|---|' + '---:|' * 9)
    for scenario in fd.SCENARIOS:
        w(f'| {scenario} | ' + ' | '.join(str(len(cells.get((scenario, x, c), []))) for x in ORDER_A for c in ORDER_C) + ' |')
    w('')
    w('## Isolation checks\n')
    pf = [r['preflight'] for r in runs]
    w(f'- Before every run the workspace list was read through the interface under test with the agent\'s own environment: '
      f'{sum(p.get("ok", False) for p in pf)}/{len(pf)} passed with exactly `{fd.TEAM}`; '
      f'{sum(p.get("attempts", 1) > 1 for p in pf)} needed more than one attempt.')
    flagged = [r["run_id"] for r in runs if r.get("isolation_flags")]
    w(f'- Runs whose transcript mentions the operator\'s own MSGA paths: {len(flagged)}'
      f'{" (" + ", ".join("`" + x + "`" for x in flagged) + "; the agent looked at the path and the mask showed it an empty directory)" if flagged else ""}.')
    w(f'- Write requests that reached the fake Slack during runs (all refused): '
      f'{sum(r["slack_api"]["refused_writes"] for r in done)}.')
    probes = sorted((RESULTS / 'probes').glob('*.json')) if (RESULTS / 'probes').exists() else []
    w(f'- Agent-level probes recorded: {len(probes)} (see `probes/`); fixture team seen in '
      f'{sum(json.loads(p.read_text()).get("saw_fixture_team", False) for p in probes)} of them.')
    w('')
    w('## Caveats\n')
    for line in CAVEATS:
        w(f'- {line}')
    w('')
    (RESULTS / ('summary.md' if a.phase == 'measured' else f'summary-{a.phase}.md')).write_text('\n'.join(out) + '\n')
    (RESULTS / ('summary.json' if a.phase == 'measured' else f'summary-{a.phase}.json')).write_text(json.dumps(summary, indent=1))
    print('\n'.join(out))


if __name__ == '__main__':
    main()
