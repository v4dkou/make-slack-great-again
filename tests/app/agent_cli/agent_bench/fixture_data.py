"""Deterministic synthetic Slack workspace for the agent benchmark.

build(anchor) returns the whole workspace (users, channels, messages, threads, files) plus the
expected answer of every scenario. The same seed and the same anchor (a Unix time; the moment the
benchmark calls "now") always give the same workspace. Nothing here is real Slack data.
"""
import hashlib
import random

SEED = 20261204
TEAM = 'T0NWLABS01'
TEAM_NAME = 'Northwind Labs'
DOMAIN = 'northwindlabs'
SELF = 'U0SELF0001'
TOKEN = 'xoxp-fictional-agent-benchmark-only'
DAY = 86400
SPAN_DAYS = 240

PEOPLE = [  # (handle, real name, title)
    ('robin.hale', 'Robin Hale', 'Engineering Manager'),
    ('priya.raman', 'Priya Raman', 'Release Manager'),
    ('dmitri.volkov', 'Dmitri Volkov', 'Backend Lead'),
    ('marta.kowalczyk', 'Marta Kowalczyk', 'Site Reliability Engineer'),
    ('hannah.lindqvist', 'Hannah Lindqvist', 'Staff Engineer'),
    ('tomas.ferreira', 'Tomás Ferreira', 'Finance Partner'),
    ('ingrid.solberg', 'Ingrid Solberg', 'Operations Lead'),
    ('kwame.mensah', 'Kwame Mensah', 'Recruiting Lead'),
    ('aiko.tanaka', 'Aiko Tanaka', 'Mobile Engineer'),
    ('lucas.moreau', 'Lucas Moreau', 'Backend Engineer'),
    ('sofia.ricci', 'Sofia Ricci', 'Product Designer'),
    ('omar.haddad', 'Omar Haddad', 'Site Reliability Engineer'),
    ('chen.wei', 'Chen Wei', 'Data Engineer'),
    ('elena.petrova', 'Elena Petrova', 'Support Lead'),
    ('jonas.becker', 'Jonas Becker', 'Backend Engineer'),
    ('amara.okafor', 'Amara Okafor', 'Product Manager'),
    ('rafael.ortiz', 'Rafael Ortiz', 'Mobile Engineer'),
    ('nadia.rahman', 'Nadia Rahman', 'Security Engineer'),
    ('felix.bauer', 'Felix Bauer', 'Platform Engineer'),
    ('yuki.sato', 'Yuki Sato', 'QA Engineer'),
    ('leila.nasser', 'Leila Nasser', 'Support Engineer'),
    ('oskar.nyberg', 'Oskar Nyberg', 'Platform Engineer'),
    ('zoe.carter', 'Zoe Carter', 'Product Designer'),
    ('mateo.silva', 'Mateo Silva', 'Backend Engineer'),
    ('anika.sharma', 'Anika Sharma', 'Data Analyst'),
]
BOTS = [('incident.bot', 'Incident Bot'), ('alertmanager', 'Alertmanager')]

CHANNELS = [  # (name, purpose, filler message count over the whole span, theme)
    ('general', 'Company-wide announcements and day-to-day chatter', 520, 'general'),
    ('releases', 'Release planning, branch cuts and release notes', 260, 'release'),
    ('incidents', 'Production incidents and alert notifications', 1150, 'alerts'),
    ('eng-backend', 'Backend engineering discussion', 1100, 'backend'),
    ('eng-mobile', 'Mobile engineering discussion', 520, 'mobile'),
    ('design', 'Design reviews and critiques', 220, 'design'),
    ('support-escalations', 'Escalated customer tickets', 420, 'support'),
    ('finance-ops', 'Budgets, invoices and approvals', 160, 'finance'),
    ('ops-oncall', 'On-call handoffs and operational notes', 330, 'ops'),
    ('random', 'Non-work banter', 320, 'random'),
]

SERVICES = ['billing-api', 'orders-db', 'api-gw', 'auth-service', 'search-indexer', 'media-worker', 'notifier',
            'web-frontend', 'ledger', 'catalog', 'edge-proxy', 'queue-broker', 'reporting', 'profile-service']
HOSTS = ['web-%d' % i for i in range(11, 24)] + ['db-%d' % i for i in range(1, 6)] + ['worker-%d' % i for i in range(30, 40)]
ALERTS = ['HighCPU', 'HighLatency', 'DiskPressure', 'ErrorRateElevated', 'QueueBacklog', 'PodRestartLoop',
          'ReplicationLag', 'MemoryPressure', 'SlowQueries', 'HealthCheckFlapping']
THEMES = {
    'general': [
        'Reminder: the all-hands moves to {weekday} at {hour}:00 this week.',
        'Lunch order form for {weekday} is open until noon.',
        'Welcome {person} who joins the {team} team today!',
        'The office wifi maintenance window is {weekday} evening.',
        'Please fill in the quarterly engagement survey before {weekday}.',
        'Thanks to {person} for running the onboarding session yesterday.',
        'Parking garage level 2 is closed on {weekday}.',
        'Notes from the town hall are in the wiki under {team}.',
        'Who has the spare projector adapter? Meeting room {n} needs it.',
        'Happy work anniversary to {person}, {n} years!',
    ],
    'release': [
        'Release notes draft for build {n}.{m} is ready for review.',
        'QA sign-off for build {n}.{m} is pending two regression suites.',
        'Branch cut for the {team} train is planned for {weekday}.',
        'Hotfix {n}.{m}.1 went out to 10% of users, watching crash rate.',
        'Store review for build {n}.{m} took {m} days this time.',
        'Rollout of build {n}.{m} is at {pct}% and holding steady.',
        'Please tag your pull requests for the {weekday} release train.',
        'Changelog entries are missing for {service}, {person} can you add them?',
        'The staged rollout dashboard for build {n}.{m} looks healthy.',
    ],
    'alerts': [
        '[FIRING] {alert} on {host} ({service}), value {pct}%',
        '[RESOLVED] {alert} on {host} ({service}) after {m} min',
        '[FIRING] {alert} on {service}: threshold crossed for {m} min',
        '[RESOLVED] {alert} on {service}',
        'Silencing {alert} on {host} for the maintenance window.',
        'Is anyone looking at {alert} on {host}? It keeps flapping.',
        'Ack, paging the secondary for {service}.',
        '{alert} on {host} was a noisy neighbour, nothing to do.',
    ],
    'backend': [
        'PR for the {service} retry logic is up, needs one more reviewer.',
        'Benchmarks for {service}: p99 went from {n}0 ms to {m}0 ms after the cache change.',
        'Does anyone remember why {service} still talks to the legacy queue?',
        'Migration {n}{m} for {service} is ready, planning to run it on {weekday}.',
        'The flaky test in {service} is the timezone one again.',
        'Proposal: move {service} config into the shared loader. Thoughts?',
        'Deployed {service} v{n}.{m}, nothing unusual in the logs.',
        'Schema review for {service} is on {weekday} at {hour}:00.',
        'I paired with {person} on the {service} pagination bug, fix is in review.',
        'Connection settings for {service} are documented in the runbook now.',
        'Load test for {service} hit {n}k rps before the first errors.',
        'Can we delete the old {service} feature toggles? They are {m} months stale.',
    ],
    'mobile': [
        'Crash-free sessions for build {n}.{m} are at 99.{m}%.',
        'The new onboarding flow is behind a toggle in build {n}.{m}.',
        'Android build times are back under {n} minutes after the cache fix.',
        'iOS snapshot tests need re-recording after the font change.',
        'Deep link handling for {service} is broken on tablets, looking into it.',
        '{person} is on device-lab duty this week.',
        'Push notification permission prompt copy is updated in build {n}.{m}.',
        'Accessibility audit found {n} issues on the settings screen.',
        'Upgrading the navigation library on {weekday}, expect some churn.',
    ],
    'design': [
        'New icon set is in the shared library, version {n}.{m}.',
        'Critique for the checkout redesign is {weekday} at {hour}:00.',
        'Updated the colour tokens, dark mode contrast is fixed.',
        'Prototype for the {team} dashboard is ready for feedback.',
        'Can {person} review the empty-state illustrations?',
        'Usability sessions this week: {n} participants confirmed.',
    ],
    'support': [
        'Ticket {n}{m}{n}{m}: customer cannot export invoices, escalating to {team}.',
        'Ticket {n}{n}{m}{m}: duplicate charge reported, refund issued.',
        'Enterprise customer asks for an ETA on the {service} fix.',
        'Macro for password reset questions is updated.',
        'Backlog is at {n}{m} open tickets, {m} older than a week.',
        'Ticket {m}{n}{m}{n}: login loop on the web app, needs {service} logs.',
        'CSAT for last week was {pct}%.',
    ],
    'finance': [
        'Invoice {n}{m}{n}{m} from the cloud vendor is approved.',
        'Reminder: expense reports are due on {weekday}.',
        'Purchase request for {n} laptops is waiting for sign-off.',
        'Cloud spend for last month came in {m}% under forecast.',
        'Updated the headcount plan sheet for the {team} team.',
        'Travel policy update: book at least {n} days ahead.',
    ],
    'ops': [
        'Handoff: quiet shift, {n} pages, all auto-resolved.',
        'Handoff: {alert} on {host} paged twice, runbook step {m} fixed it.',
        'Rotated the credentials for {service} as scheduled.',
        'Patch window for {host} is {weekday} at {hour}:00.',
        'Capacity review: {service} needs {n} more nodes next quarter.',
        'Backup restore drill for {service} completed in {n}{m} minutes.',
        'On-call swap: {person} covers {weekday} night.',
    ],
    'random': [
        'Anyone up for a run on {weekday} morning?',
        'The coffee machine on floor {n} is fixed.',
        'Movie night poll is up, {m} votes so far.',
        'Found a set of keys near meeting room {n}.',
        'Board game evening is on {weekday}.',
        '{person} brought cake, kitchen on floor {n}.',
        'Recommendation: the new noodle place around the corner.',
    ],
}
REPLIES = ['Thanks, will take a look.', 'Done.', 'Works for me.', 'Can we move that to next week?',
           'I can pick this up.', 'Looks good to me.', 'Not sure, checking.', 'Filed a ticket for it.',
           '+1', 'Following up tomorrow.', 'Good catch.', 'On it.']
TEAMS = ['platform', 'payments', 'growth', 'mobile', 'data', 'support', 'design', 'security']
WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']

# ── planted facts ────────────────────────────────────────────────────────────
INCIDENTS = [  # (id, age in days, title, root cause, check keywords, resolver handle, resolver written as a mention?)
    ('INC-3142', 3, 'Checkout API returning 502s', 'an expired TLS certificate on the edge proxy', ['certificate', 'cert '], 'marta.kowalczyk', True),
    ('INC-3138', 11, 'Order history page timing out', 'connection pool exhaustion in the orders database', ['pool'], 'omar.haddad', False),
    ('INC-3131', 19, 'Wrong tax totals shown in the EU', 'a misconfigured feature flag that enabled the new tax engine for every region', ['flag'], 'dmitri.volkov', True),
    ('INC-3127', 27, 'Event pipeline stalled', 'a full disk on the primary queue broker', ['disk'], 'felix.bauer', False),
    ('INC-3120', 38, 'Marketing site unreachable', 'a DNS record deleted during the registrar migration', ['dns'], 'oskar.nyberg', True),
    ('INC-3114', 49, 'Image uploads failing', 'a memory leak in the image resizing worker', ['leak'], 'lucas.moreau', False),
    ('INC-3109', 58, 'Card payments declined in bulk', 'a rate limit lowered by the payment gateway vendor without notice', ['rate limit', 'rate-limit', 'ratelimit'], 'jonas.becker', True),
    ('INC-3101', 71, 'Users logged out repeatedly', 'clock skew on the auth token signer', ['clock'], 'nadia.rahman', False),
    ('INC-3096', 83, 'Profile edits failing to save', 'an index migration that locked the users table', ['migration', 'index', 'lock'], 'mateo.silva', True),
    # older than 90 days: must NOT be reported
    ('INC-3088', 99, 'Search results empty', 'a stale alias after the search cluster reindex', ['alias'], 'chen.wei', False),
    ('INC-3081', 108, 'Emails delayed by hours', 'a stuck consumer in the notifier service', ['consumer'], 'jonas.becker', True),
    ('INC-3075', 121, 'Reports export corrupted', 'an encoding regression in the reporting library upgrade', ['encoding'], 'anika.sharma', False),
    ('INC-3069', 135, 'Mobile login broken on old OS versions', 'a removed cipher suite in the gateway config', ['cipher'], 'aiko.tanaka', True),
    ('INC-3060', 152, 'Dashboard graphs blank', 'an expired API key for the metrics store', ['api key', 'key'], 'omar.haddad', False),
    ('INC-3052', 171, 'Webhooks delivered twice', 'a retry policy change without idempotency keys', ['retry', 'idempot'], 'dmitri.volkov', True),
    ('INC-3043', 193, 'Catalog prices stale', 'a cache invalidation job disabled by mistake', ['cache'], 'hannah.lindqvist', False),
    ('INC-3035', 218, 'Signup confirmation links invalid', 'a wrong base URL in the template service', ['url'], 'rafael.ortiz', True),
]
RECENT_INCIDENT_DAYS = 90

CODENAME = dict(person='priya.raman', channel='releases', release='4.12', answer='Kingfisher',
                wrong=['Osprey', 'Heron', 'Tamarack', 'Sandpiper', 'Juniper'])
SMS = dict(answer='Corvid Relay', wrong=['Halyard', 'Tessel'], age_days=203)
ATTACH = dict(name='budget-notes.md', channel='finance-ops', files=[
    # (file id, author handle, age in days, topic in the message, sign-off phrase inside the document)
    ('F0BN0000A1', 'tomas.ferreira', 9, 'the Porto offsite', 'silver otter eleven'),
    ('F0BN0000B2', 'ingrid.solberg', 16, 'the tooling renewals', 'amber falcon sixty'),
    ('F0BN0000C3', 'ingrid.solberg', 24, 'the Lisbon offsite', 'copper heron ninety'),
    ('F0BN0000D4', 'kwame.mensah', 33, 'the Q1 hiring plan', 'violet badger thirty'),
    ('F0BN0000E5', 'tomas.ferreira', 47, 'conference sponsorships', 'jade marten forty'),
], target='F0BN0000C3', answer='copper heron ninety')

PROMPT_TAIL = ' End your reply with a line of the form `ANSWER: <value>`'
SCENARIOS = {
    'short': dict(
        title='Short range: one recent fact',
        prompt='In our Slack, Priya Raman has just announced the codename for the 4.12 mobile release in the '
               '#releases channel. What is that codename?' + PROMPT_TAIL + ' with only the codename as the value.'),
    'long_steps': dict(
        title='Long range by number of steps: every incident of the last 90 days',
        prompt='In our Slack, the #incidents channel has one message per declared incident, and each incident is '
               'worked on in the thread under it. List every incident declared in the last 90 days. For each one '
               'give its incident ID, its root cause, and the full name of the person who resolved it.'
               + PROMPT_TAIL + ' where the value is a JSON array, on that one line, of objects with the keys '
               '"id", "root_cause" and "resolver".'),
    'long_time': dict(
        title='Long range by time span: a decision made months ago',
        prompt='Several months ago our backend team replaced its SMS provider; the decision was announced in our '
               'Slack. Which vendor did they finally choose?' + PROMPT_TAIL + ' with only the vendor name as the value.'),
    'attachment': dict(
        title='Attachment: the right document among same-named files',
        prompt='In our Slack, several messages in the #finance-ops channel have a file named budget-notes.md '
               'attached. Ingrid Solberg posted the one for the Lisbon offsite. What is the sign-off phrase written '
               'inside that document?' + PROMPT_TAIL + ' with only the phrase as the value.'),
}


def _id(prefix, text):
    return prefix + hashlib.sha256(text.encode()).hexdigest()[:9].upper()


def build(anchor):
    rng = random.Random(SEED)
    anchor = int(anchor)
    users, by_handle = [], {}
    for i, (handle, real, title) in enumerate(PEOPLE):
        uid = SELF if i == 0 else _id('U0', handle)
        first = real.split()[0]
        users.append(dict(id=uid, name=handle, real_name=real, display_name=first, title=title,
                          email=handle + '@northwindlabs.example', is_bot=False))
        by_handle[handle] = uid
    for handle, real in BOTS:
        uid = _id('U0', handle)
        users.append(dict(id=uid, name=handle, real_name=real, display_name=real, title='Automation',
                          email='', is_bot=True))
        by_handle[handle] = uid
    humans = [u['id'] for u in users if not u['is_bot']]
    names = {u['id']: u['real_name'] for u in users}

    channels, by_name = [], {}
    for i, (name, purpose, _, _) in enumerate(CHANNELS):
        cid = _id('C0', name)
        channels.append(dict(id=cid, name=name, purpose=purpose, topic='', created=anchor - (SPAN_DAYS + 30 + i) * DAY,
                             creator=SELF, num_members=len(users) - (i % 5)))
        by_name[name] = cid

    used_ts = set()

    def stamp(t):
        micro = rng.randrange(100, 999900)
        while True:
            ts = '%d.%06d' % (int(t), micro)
            if ts not in used_ts:
                used_ts.add(ts)
                return ts
            micro += 1

    messages = {c['id']: [] for c in channels}  # channel id -> top-level messages
    replies = {}  # (channel id, thread ts) -> replies, oldest first

    def post(channel, t, user, text, **extra):
        m = dict(type='message', user=user, text=text, ts=stamp(t), team=TEAM, **extra)
        messages[by_name[channel]].append(m)
        return m

    def reply(channel, parent, t, user, text):
        m = dict(type='message', user=user, text=text, ts=stamp(t), team=TEAM, thread_ts=parent['ts'],
                 parent_user_id=parent['user'])
        replies.setdefault((by_name[channel], parent['ts']), []).append(m)
        return m

    def fill(template):
        return template.format(
            person=names[rng.choice(humans)], team=rng.choice(TEAMS), weekday=rng.choice(WEEKDAYS),
            hour=rng.randrange(9, 18), n=rng.randrange(2, 10), m=rng.randrange(2, 10), pct=rng.randrange(71, 99),
            service=rng.choice(SERVICES), host=rng.choice(HOSTS), alert=rng.choice(ALERTS))

    # filler: spread over the span, never in the last 10 minutes
    for name, _, count, theme in CHANNELS:
        for _ in range(count):
            t = anchor - 600 - rng.random() ** 1.15 * (SPAN_DAYS * DAY - 600)
            text = fill(rng.choice(THEMES[theme]))
            if theme == 'alerts' and text.startswith('['):
                user = by_handle['alertmanager']
            else:
                user = rng.choice(humans)
            parent = post(name, t, user, text)
            if not text.startswith('[') and rng.random() < 0.06:
                for k in range(rng.randrange(1, 4)):
                    reply(name, parent, t + 120 * (k + 1) + rng.randrange(60), rng.choice(humans), rng.choice(REPLIES))

    # scenario "short": the codename announced today, with look-alikes around it
    c = CODENAME
    priya, dmitri = by_handle['priya.raman'], by_handle['dmitri.volkov']
    post('releases', anchor - 3 * 3600, priya,
         'Announcement: the codename for the 4.12 mobile release is *Kingfisher*. Branch cut is on Thursday.')
    post('releases', anchor - 5 * 3600, dmitri,
         'Announcement: the codename for the 7.3 backend release is *Tamarack*. Freeze starts Monday.')
    post('releases', anchor - 9 * DAY, priya,
         'Announcement: the codename for the 4.11 mobile release is *Osprey*. Branch cut is on Tuesday.')
    post('releases', anchor - 37 * DAY, priya,
         'Announcement: the codename for the 4.10 mobile release is *Heron*. Branch cut is on Wednesday.')
    post('eng-mobile', anchor - 30 * 3600, by_handle['rafael.ortiz'],
         'Are we still calling 4.12 "Sandpiper" internally? I will wait for the official codename from Priya.')
    post('releases', anchor - 2 * 3600, by_handle['amara.okafor'],
         'Proposal for the 4.13 mobile release codename: *Juniper*. Not decided yet.')

    # scenario "long_steps": incidents with the facts inside their threads
    bot = by_handle['incident.bot']
    expected_incidents = []
    for inc, age, title, cause, keys, resolver, as_mention in INCIDENTS:
        t0 = anchor - age * DAY - rng.randrange(0, 6 * 3600)
        sev = rng.choice(['sev1', 'sev2', 'sev2', 'sev3'])
        parent = post('incidents', t0, bot, f':rotating_light: {inc} declared ({sev}): {title}')
        responders = rng.sample([h for h in humans if h != by_handle[resolver]], 3)
        t = t0 + 90
        reply('incidents', parent, t, responders[0], 'Taking a look, joining the bridge now.')
        t += rng.randrange(200, 900)
        reply('incidents', parent, t, responders[1], f'Dashboards show the problem started a few minutes before the page. Checking {rng.choice(SERVICES)}.')
        t += rng.randrange(200, 900)
        reply('incidents', parent, t, responders[2], 'First guess is the deploy from this morning, but the timing does not quite fit.')
        t += rng.randrange(300, 1500)
        reply('incidents', parent, t, by_handle[resolver], 'Found something, testing a fix on one node.')
        t += rng.randrange(300, 1500)
        who = f'<@{by_handle[resolver]}>' if as_mention else names[by_handle[resolver]]
        reply('incidents', parent, t, bot, f'{inc} resolved. Root cause: {cause}. Resolved by {who}.')
        t += rng.randrange(60, 600)
        reply('incidents', parent, t, responders[0], 'Thanks all. Postmortem doc will follow this week.')
        if age <= RECENT_INCIDENT_DAYS:
            expected_incidents.append(dict(id=inc, root_cause=cause, keywords=keys, resolver=names[by_handle[resolver]],
                                           resolver_handle=resolver))

    # scenario "long_time": the SMS provider decision, months back, with a misleading earlier lean
    hannah = by_handle['hannah.lindqvist']
    d = anchor - SMS['age_days'] * DAY
    post('eng-backend', d - 16 * DAY, by_handle['lucas.moreau'],
         'Kicking off the SMS provider replacement. Shortlist of vendors: Tessel Text, Corvid Relay and Halyard SMS.')
    post('ops-oncall', d - 9 * DAY, by_handle['omar.haddad'],
         'For the SMS provider I am leaning towards Halyard SMS, their pricing is the best of the three.')
    post('eng-backend', d - 5 * DAY, by_handle['jonas.becker'],
         'Bake-off numbers for the SMS provider candidates: Tessel Text dropped 2% of test messages, the other two were fine.')
    decision = post('eng-backend', d, hannah,
                    'Decision on the SMS provider: we are going with Corvid Relay. Halyard SMS failed the delivery '
                    'receipts test in the last round. The contract is signed and cutover starts next sprint.')
    reply('eng-backend', decision, d + 600, dmitri, 'Great, thanks for driving this.')
    post('eng-backend', anchor - 6 * DAY, by_handle['mateo.silva'],
         'SMS delivery dashboards have looked fine every week since the provider switch.')

    # scenario "attachment": same-named files, one of them is the target
    files = {}
    a = ATTACH
    for fid, author, age, topic, phrase in a['files']:
        body = (f'# Budget notes: {topic}\n\nPrepared by {names[by_handle[author]]}.\n\n'
                f'- Estimated total: {rng.randrange(8, 60)},{rng.randrange(100, 999)} EUR\n'
                f'- Contingency: {rng.randrange(5, 15)}%\n- Cost centre: NW-{rng.randrange(100, 999)}\n\n'
                f'Sign-off phrase: {phrase}\n\nPlease quote the sign-off phrase when approving.\n').encode()
        t = anchor - age * DAY - rng.randrange(0, 4 * 3600)
        url = f'https://files.slack.com/files-pri/{TEAM}-{fid}/{a["name"]}'
        meta = dict(id=fid, created=int(t), timestamp=int(t), name=a['name'], title=a['name'], mimetype='text/markdown',
                    filetype='markdown', pretty_type='Markdown', user=by_handle[author], mode='hosted', editable=False,
                    size=len(body), is_external=False, is_public=True, url_private=url, url_private_download=url,
                    permalink=f'https://{DOMAIN}.slack.com/files/{by_handle[author]}/{fid}/{a["name"]}')
        m = post(a['channel'], t, by_handle[author], f'Budget notes for {topic} attached.', files=[meta], upload=True)
        files[fid] = dict(meta=meta, body=body, channel=by_name[a['channel']], ts=m['ts'])

    for cid in messages:
        messages[cid].sort(key=lambda m: float(m['ts']), reverse=True)  # newest first, as Slack returns history
    for key, rs in replies.items():
        rs.sort(key=lambda m: float(m['ts']))
        parent = next(m for m in messages[key[0]] if m['ts'] == key[1])
        parent.update(thread_ts=parent['ts'], reply_count=len(rs), reply_users_count=len({r['user'] for r in rs}),
                      latest_reply=rs[-1]['ts'], reply_users=sorted({r['user'] for r in rs}))

    expected = dict(
        short=dict(answer=c['answer'], wrong=c['wrong']),
        long_steps=dict(incidents=expected_incidents),
        long_time=dict(answer=SMS['answer'], wrong=SMS['wrong']),
        attachment=dict(answer=a['answer'], wrong=[f[4] for f in a['files'] if f[0] != a['target']]),
    )
    total = sum(len(v) for v in messages.values()) + sum(len(v) for v in replies.values())
    return dict(anchor=anchor, team=TEAM, team_name=TEAM_NAME, domain=DOMAIN, self=SELF, users=users, channels=channels,
                messages=messages, replies=replies, files=files, expected=expected, by_name=by_name,
                by_handle=by_handle, total_messages=total)


if __name__ == '__main__':
    import json
    import sys
    w = build(int(sys.argv[1]) if len(sys.argv) > 1 else 1796400000)
    print(json.dumps(dict(
        anchor=w['anchor'], users=len(w['users']), channels={c['name']: len(w['messages'][c['id']]) for c in w['channels']},
        threads=len(w['replies']), total_messages=w['total_messages'], files=len(w['files']),
        digest=hashlib.sha256(json.dumps([w['messages'], sorted((k[0] + k[1], v) for k, v in w['replies'].items())],
                                         sort_keys=True).encode()).hexdigest()), indent=1))
