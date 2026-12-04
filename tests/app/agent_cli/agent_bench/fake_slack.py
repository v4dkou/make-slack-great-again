"""A local, read-only stand-in for the Slack Web API, serving the workspace of fixture_data.py.

Plain HTTP on a loopback port for API methods (MSGA_SLACK_API_BASE) and TLS on 127.0.0.1:443 for
file bytes (files.slack.com is pointed at loopback by the namespace's /etc/hosts). Every request
is appended to a JSON-lines log; every write method is refused and logged as a refused write.
"""
import base64
import http.server
import json
import re
import ssl
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timezone

import fixture_data as fd

WRITE = re.compile(r'^(chat\.(?!getPermalink|scheduledMessages\.list)|reactions\.(add|remove)|drafts\.(create|update|delete)|files\.(upload|delete|'
                   r'completeUploadExternal|getUploadURLExternal)|conversations\.(join|leave|mark|create|invite|kick|archive|'
                   r'rename|setTopic|setPurpose|open|close)|usergroups\.(create|update|enable|disable|users\.update)|'
                   r'saved\.(update|clearCompleted|add|delete)|pins\.|stars\.(add|remove)|reminders\.|users\.(setPresence|'
                   r'profile\.set|prefs\.set)|dnd\.set|subscriptions\.)')


def _cursor(value):
    return base64.urlsafe_b64encode(('next_ts:' + value).encode()).decode()


def _uncursor(value):
    try:
        text = base64.urlsafe_b64decode(value.encode()).decode()
    except Exception:
        return None
    return text[8:] if text.startswith('next_ts:') else None


class Workspace:
    def __init__(self, anchor):
        self.w = w = fd.build(anchor)
        self.users = {u['id']: u for u in w['users']}
        self.channels = {c['id']: c for c in w['channels']}
        self.flat = []  # every message with its channel, for search
        for cid, ms in w['messages'].items():
            self.flat += [(cid, m) for m in ms]
        for (cid, _), rs in w['replies'].items():
            self.flat += [(cid, m) for m in rs]
        self.flat.sort(key=lambda x: float(x[1]['ts']), reverse=True)

    def user(self, u):
        return dict(id=u['id'], team_id=fd.TEAM, name=u['name'], deleted=False, real_name=u['real_name'], tz='Etc/UTC',
                    tz_label='UTC', tz_offset=0, is_bot=u['is_bot'], is_admin=False, is_owner=False, is_restricted=False,
                    is_ultra_restricted=False, is_app_user=False, updated=self.w['anchor'] - 400 * fd.DAY,
                    profile=dict(real_name=u['real_name'], real_name_normalized=u['real_name'], display_name=u['display_name'],
                                 display_name_normalized=u['display_name'], title=u['title'], email=u['email'], team=fd.TEAM,
                                 first_name=u['real_name'].split()[0], last_name=u['real_name'].split()[-1]))

    def channel(self, c):
        return dict(id=c['id'], name=c['name'], name_normalized=c['name'], is_channel=True, is_group=False, is_im=False,
                    is_mpim=False, is_private=False, is_archived=False, is_general=c['name'] == 'general', is_shared=False,
                    is_ext_shared=False, is_org_shared=False, is_member=True, created=c['created'], creator=c['creator'],
                    unlinked=0, context_team_id=fd.TEAM, updated=c['created'] * 1000, num_members=c['num_members'],
                    topic=dict(value=c['topic'], creator='', last_set=0),
                    purpose=dict(value=c['purpose'], creator=c['creator'], last_set=c['created']), previous_names=[])

    def find_channel(self, value):
        value = value.strip().lstrip('#')
        m = re.match(r'<#(C\w+)(\|[^>]*)?>', value)
        if m:
            value = m[1]
        if value in self.channels:
            return value
        return self.w['by_name'].get(value.lower())

    def find_user(self, value):
        value = value.strip().lstrip('@')
        m = re.match(r'<@(U\w+)(\|[^>]*)?>', value)
        if m:
            value = m[1]
        if value in self.users:
            return value
        low = value.lower()
        for u in self.w['users']:
            if low in (u['name'].lower(), u['real_name'].lower(), u['display_name'].lower()):
                return u['id']
        return None

    def permalink(self, cid, m):
        url = f"https://{fd.DOMAIN}.slack.com/archives/{cid}/p{m['ts'].replace('.', '')}"
        if m.get('thread_ts') and m['thread_ts'] != m['ts']:
            url += f"?thread_ts={m['thread_ts']}&cid={cid}"
        return url

    def page(self, items, form, default_limit):
        """Slack-style ts window + cursor over a list that is already in reply order."""
        latest = float(form.get('latest') or 'inf')
        oldest = float(form.get('oldest') or 0)
        inclusive = form.get('inclusive') in ('1', 'true', 'True')
        if inclusive:
            items = [m for m in items if oldest <= float(m['ts']) <= latest]
        else:
            items = [m for m in items if oldest < float(m['ts']) < latest]
        after = _uncursor(form['cursor']) if form.get('cursor') else None
        if form.get('cursor') and after is None:
            return None
        if after is not None:
            index = next((i for i, m in enumerate(items) if m['ts'] == after), None)
            if index is None:
                return None
            items = items[index + 1:]
        try:
            limit = max(1, min(999, int(form.get('limit') or default_limit)))
        except ValueError:
            limit = default_limit
        chunk, more = items[:limit], len(items) > limit
        out = dict(ok=True, messages=chunk, has_more=more)
        if more:
            out['response_metadata'] = dict(next_cursor=_cursor(chunk[-1]['ts']))
        return out

    def search(self, form):
        query = form.get('query', '')
        chan = who = None
        before = after = None
        terms = []
        impossible = False
        for token in re.findall(r'"[^"]*"|\S+', query):
            low = token.lower()
            if low.startswith('in:'):
                chan = self.find_channel(token[3:])
                impossible |= chan is None
            elif low.startswith('from:'):
                who = self.find_user(token[5:])
                impossible |= who is None
            elif low.startswith(('before:', 'after:', 'on:')):
                key, value = low.split(':', 1)
                try:
                    day = datetime.strptime(value, '%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    continue
                if key == 'before':
                    before = day
                elif key == 'after':
                    after = day + fd.DAY
                else:
                    after, before = day, day + fd.DAY
            elif low.startswith(('during:', 'has:', 'is:', 'with:')):
                continue
            else:
                word = token.strip('"').strip('*').lower()
                if word:
                    terms.append(word)
        hits = []
        if not impossible:
            patterns = [re.compile(r'(?<![a-z0-9])' + re.escape(t)) for t in terms]
            for cid, m in self.flat:
                if chan and cid != chan or who and m['user'] != who:
                    continue
                t = float(m['ts'])
                if before is not None and t >= before or after is not None and t < after:
                    continue
                text = m['text'].lower()
                if m.get('files'):
                    text += ' ' + ' '.join(f['name'].lower() for f in m['files'])
                counts = [len(p.findall(text)) for p in patterns]
                if all(counts):
                    hits.append((sum(counts), t, cid, m))
        if form.get('sort', 'score') == 'timestamp':
            hits.sort(key=lambda h: h[1], reverse=form.get('sort_dir', 'desc') != 'asc')
        else:
            hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
        try:
            count = max(1, min(100, int(form.get('count') or 20)))
            page = max(1, int(form.get('page') or 1))
        except ValueError:
            count, page = 20, 1
        if form.get('cursor') and form['cursor'] != '*':
            after_ts = _uncursor(form['cursor'])
            index = next((i for i, h in enumerate(hits) if h[3]['ts'] == after_ts), -1)
            chunk = hits[index + 1:index + 1 + count]
            page = (index + 1) // count + 1
        else:
            chunk = hits[(page - 1) * count:page * count]
        matches = []
        for _, _, cid, m in chunk:
            c = self.channels[cid]
            item = dict(iid=m['ts'], team=fd.TEAM, type='message', user=m['user'], username=self.users[m['user']]['name'],
                        ts=m['ts'], text=m['text'], permalink=self.permalink(cid, m),
                        channel=dict(id=cid, name=c['name'], is_channel=True, is_group=False, is_im=False, is_mpim=False,
                                     is_private=False, is_shared=False, is_org_shared=False, is_ext_shared=False))
            if m.get('files'):
                item['files'] = m['files']
            matches.append(item)
        pages = max(1, -(-len(hits) // count))
        out = dict(ok=True, query=query, messages=dict(
            total=len(hits), matches=matches,
            pagination=dict(total_count=len(hits), page=page, per_page=count, page_count=pages,
                            first=(page - 1) * count + 1 if chunk else 0, last=(page - 1) * count + len(chunk)),
            paging=dict(count=count, total=len(hits), page=page, pages=pages)))
        if chunk and (page * count < len(hits)):
            out['response_metadata'] = dict(next_cursor=_cursor(chunk[-1][3]['ts']))
        return out

    def file(self, fid):
        f = self.w['files'][fid]
        return dict(f['meta'], channels=[f['channel']], groups=[], ims=[], comments_count=0,
                    shares=dict(public={f['channel']: [dict(ts=f['ts'], channel_name='finance-ops', team_id=fd.TEAM,
                                                            share_user_id=f['meta']['user'], reply_count=0)]}))

    def call(self, method, form):
        w = self.w
        if WRITE.match(method):
            return dict(ok=False, error='fixture_read_only'), 'refused_write'
        if method == 'auth.test':
            return dict(ok=True, url=f'https://{fd.DOMAIN}.slack.com/', team=fd.TEAM_NAME, user='robin.hale', team_id=fd.TEAM,
                        user_id=fd.SELF, is_enterprise_install=False), None
        if method == 'team.info':
            return dict(ok=True, team=dict(id=fd.TEAM, name=fd.TEAM_NAME, domain=fd.DOMAIN, url=f'https://{fd.DOMAIN}.slack.com/',
                                           email_domain='northwindlabs.example', icon={})), None
        if method == 'users.list':
            members = [self.user(u) for u in w['users']]
            return dict(ok=True, members=members, cache_ts=w['anchor'], response_metadata=dict(next_cursor='')), None
        if method in ('users.info', 'users.profile.get'):
            uid = form.get('user') or fd.SELF
            if uid not in self.users:
                return dict(ok=False, error='user_not_found'), None
            u = self.user(self.users[uid])
            return dict(ok=True, user=u, profile=u['profile']), None
        if method in ('conversations.list', 'users.conversations'):
            types = form.get('types', 'public_channel')
            chans = [self.channel(c) for c in w['channels']] if 'public_channel' in types else []
            return dict(ok=True, channels=chans, response_metadata=dict(next_cursor='')), None
        if method == 'conversations.info':
            cid = form.get('channel', '')
            if cid not in self.channels:
                return dict(ok=False, error='channel_not_found'), None
            return dict(ok=True, channel=self.channel(self.channels[cid])), None
        if method == 'conversations.members':
            if form.get('channel', '') not in self.channels:
                return dict(ok=False, error='channel_not_found'), None
            return dict(ok=True, members=[u['id'] for u in w['users']], response_metadata=dict(next_cursor='')), None
        if method == 'conversations.history':
            cid = form.get('channel', '')
            if cid not in self.channels:
                return dict(ok=False, error='channel_not_found'), None
            out = self.page(w['messages'][cid], form, 100)
            return (out, None) if out else (dict(ok=False, error='invalid_cursor'), None)
        if method == 'conversations.replies':
            cid, ts = form.get('channel', ''), form.get('ts', '')
            if cid not in self.channels:
                return dict(ok=False, error='channel_not_found'), None
            parent = next((m for m in w['messages'][cid] if m['ts'] == ts), None)
            if parent is None:  # a reply's ts: Slack answers with that thread's parent first
                for (c2, pts), rs in w['replies'].items():
                    if c2 == cid and any(r['ts'] == ts for r in rs):
                        parent = next(m for m in w['messages'][cid] if m['ts'] == pts)
                        break
            if parent is None:
                return dict(ok=False, error='thread_not_found'), None
            rs = w['replies'].get((cid, parent['ts']), [])
            out = self.page(rs, form, 1000)
            if not out:
                return dict(ok=False, error='invalid_cursor'), None
            if not form.get('cursor'):
                out['messages'] = [parent] + out['messages']
            return out, None
        if method == 'search.messages':
            return self.search(form), None
        if method == 'files.info':
            fid = form.get('file', '')
            if fid not in w['files']:
                return dict(ok=False, error='file_not_found'), None
            return dict(ok=True, file=self.file(fid), comments=[], response_metadata=dict(next_cursor='')), None
        if method == 'files.list':
            files = [self.file(fid) for fid, f in w['files'].items()
                     if form.get('channel') in (None, '', f['channel']) and form.get('user') in (None, '', f['meta']['user'])]
            files.sort(key=lambda f: f['created'], reverse=True)
            return dict(ok=True, files=files, paging=dict(count=100, total=len(files), page=1, pages=1)), None
        if method == 'chat.getPermalink':
            cid, ts = form.get('channel', ''), form.get('message_ts', '')
            for c2, m in self.flat:
                if c2 == cid and m['ts'] == ts:
                    return dict(ok=True, channel=cid, permalink=self.permalink(cid, m)), None
            return dict(ok=False, error='message_not_found'), None
        if method in ('rtm.connect', 'rtm.start', 'apps.connections.open'):
            return dict(ok=False, error='not_allowed_token_type'), None
        if method == 'emoji.list':
            return dict(ok=True, emoji={}), None
        if method in ('usergroups.list',):
            return dict(ok=True, usergroups=[]), None
        if method == 'usergroups.users.list':
            return dict(ok=True, users=[]), None
        if method == 'users.prefs.get':
            return dict(ok=True, prefs={}), None
        if method == 'client.counts':
            return dict(ok=True, channels=[], mpims=[], ims=[], threads=dict(has_unreads=False, mention_count=0)), None
        if method in ('saved.list', 'drafts.list', 'stars.list', 'pins.list', 'reminders.list', 'chat.scheduledMessages.list'):
            return dict(ok=True, saved_items=[], drafts=[], items=[], scheduled_messages=[], response_metadata=dict(next_cursor='')), None
        if method == 'dnd.info':
            return dict(ok=True, dnd_enabled=False), None
        if method == 'users.getPresence':
            return dict(ok=True, presence='active'), None
        return dict(ok=True), 'unknown_method'


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    # Headers and body leave in one write. Unbuffered (the default) they left as two small segments, and Nagle's
    # algorithm held the second until the desktop's delayed ACK: an accidental 40 ms on every response.
    wbufsize = 65536

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind='application/json'):
        if self.server.fixture.delay:  # the stated stand-in for the network distance to Slack
            time.sleep(self.server.fixture.delay)
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorised(self, form=None):
        if self.headers.get('Authorization') == 'Bearer ' + fd.TOKEN:
            return True
        return bool(form) and form.get('token') == fd.TOKEN

    def api(self, form):
        fx = self.server.fixture
        method = urllib.parse.urlsplit(self.path).path.split('/')[-1]
        if not self.authorised(form):
            fx.log(method, form, 'invalid_auth', 0)
            self.reply(200, b'{"ok":false,"error":"invalid_auth"}')
            return
        out, flag = fx.workspace.call(method, form)
        body = json.dumps(out, separators=(',', ':'), ensure_ascii=False).encode()
        fx.log(method, form, flag or ('ok' if out.get('ok') else out.get('error')), len(body))
        self.reply(200, body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
        if 'json' in self.headers.get('Content-Type', ''):
            try:
                form = {k: v if isinstance(v, str) else json.dumps(v) for k, v in json.loads(raw or b'{}').items()}
            except ValueError:
                form = {}
        else:
            form = {k: v[-1] for k, v in urllib.parse.parse_qs(raw.decode(), keep_blank_values=True).items()}
        form.update({k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()})
        self.api(form)

    def do_GET(self):
        fx = self.server.fixture
        parts = urllib.parse.urlsplit(self.path)
        m = re.match(rf'^/files-pri/{fd.TEAM}-(F\w+)/', parts.path)
        if not m:
            if '/api/' in parts.path:
                self.api({k: v[-1] for k, v in urllib.parse.parse_qs(parts.query).items()})
                return
            fx.log('GET ' + parts.path, {}, 'not_found', 0)
            self.reply(404, b'not found', 'text/plain')
            return
        f = fx.workspace.w['files'].get(m[1])
        if not self.authorised() or f is None:
            fx.log('file.download', dict(file=m[1]), 'forbidden', 0)
            self.reply(403, b'forbidden', 'text/plain')
            return
        fx.log('file.download', dict(file=m[1]), 'ok', len(f['body']))
        self.reply(200, f['body'], 'text/markdown')


class Fixture:
    """Starts the API listener (loopback, any free port) and the TLS file listener on 127.0.0.1:443."""

    def __init__(self, folder, anchor, log_path, delay_ms=0):
        self.delay = delay_ms / 1000
        folder.mkdir(mode=0o700)
        self.workspace = Workspace(anchor)
        self.lock = threading.Lock()
        self.log_file = open(log_path, 'a', buffering=1)
        self.calls = 0
        run = lambda *a: subprocess.run(['openssl', *a], cwd=folder, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'ca.key', '-out', 'ca.pem', '-days', '2',
            '-subj', '/CN=Offline Fixture CA', '-addext', 'basicConstraints=critical,CA:TRUE')
        run('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'server.key', '-out', 'server.csr', '-subj', '/CN=files.slack.com')
        (folder / 'ext').write_text(f'subjectAltName=DNS:files.slack.com,DNS:{fd.DOMAIN}.slack.com,DNS:slack.com\nextendedKeyUsage=serverAuth\n')
        run('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-CAcreateserial', '-out', 'server.pem',
            '-days', '2', '-sha256', '-extfile', 'ext')
        self.ca = str(folder / 'ca.pem')
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(folder / 'server.pem', folder / 'server.key')
        self.api_server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.secure = http.server.ThreadingHTTPServer(('127.0.0.1', 443), Handler)
        self.secure.socket = ctx.wrap_socket(self.secure.socket, server_side=True)
        for s in (self.api_server, self.secure):
            s.fixture = self
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.api_server.server_port}/api/'

    def log(self, method, form, outcome, size):
        keep = {k: v for k, v in form.items() if k in ('channel', 'ts', 'cursor', 'limit', 'oldest', 'latest', 'query', 'count',
                                                       'page', 'file', 'user', 'types', 'sort', 'sort_dir', 'inclusive')}
        with self.lock:
            self.calls += 1
            self.log_file.write(json.dumps(dict(t=time.time(), method=method, outcome=outcome, bytes=size, args=keep)) + '\n')
