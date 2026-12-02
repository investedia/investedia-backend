"""Minimal Buffer GraphQL client (https://developers.buffer.com). The key comes from INVESTEDIA_BUFFER,
is only ever placed in the Authorization header, and is never printed, logged or stored.
Writes are refused unless live publishing is on AND the draft is approved (checked by the caller and again here)."""
import json, os, time, urllib.request, urllib.error
from . import config

API = 'https://api.buffer.com'


class BufferError(Exception):
    pass


def _key():
    k = os.environ.get('INVESTEDIA_BUFFER', '').strip()
    if not k:
        raise BufferError('INVESTEDIA_BUFFER is not set in this environment')
    return k


def _redact(text):
    k = os.environ.get('INVESTEDIA_BUFFER', '')
    return text.replace(k, '***') if k else text


class Buffer:
    def __init__(self, max_calls=config.LIMITS['api_calls_per_run']):
        self.calls = 0
        self.max_calls = max_calls
        self.rate = None

    def gql(self, query, variables=None):
        if self.calls >= self.max_calls:
            raise BufferError('call budget for this run used up (free-plan safety cap)')
        self.calls += 1
        body = json.dumps({'query': query, 'variables': variables or {}}).encode()
        req = urllib.request.Request(API, data=body, method='POST', headers={
            'Authorization': 'Bearer ' + _key(), 'Content-Type': 'application/json', 'User-Agent': 'investedia-social/1'})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    self.rate = r.headers.get('RateLimit')
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    time.sleep(min(60, int(e.headers.get('Retry-After') or 30)))
                    continue
                raise BufferError(_redact(f'HTTP {e.code}: {e.read()[:300].decode(errors="replace")}')) from None
            except urllib.error.URLError as e:
                raise BufferError(_redact(f'network error: {e.reason}')) from None
        if data.get('errors'):
            raise BufferError(_redact('; '.join(f"{x.get('extensions', {}).get('code', '')} {x.get('message')}" for x in data['errors'])))
        return data['data']

    # --- read ---
    def organizations(self):
        return self.gql('query { account { organizations { id name } } }')['account']['organizations']

    def channels(self, org_id):
        q = 'query($o: OrganizationId!) { channels(input: {organizationId: $o}) { id name displayName service isQueuePaused isDisconnected timezone } }'
        return self.gql(q, {'o': org_id})['channels']

    def verify(self):
        """Read-only connection check. Returns a summary safe to print (no ids, no email, no key)."""
        orgs = self.organizations()
        out = {'ok': True, 'organizations': len(orgs), 'channels': []}
        for o in orgs:
            for c in self.channels(o['id']):
                out['channels'].append({'service': c['service'], 'paused': c.get('isQueuePaused'), 'disconnected': c.get('isDisconnected'), 'timezone': c.get('timezone')})
        out['rate_limit'] = self.rate
        return out

    # --- write (guarded) ---
    def create_post(self, draft, channel_id, image_url=None, as_draft=True):
        if os.path.exists(config.EMERGENCY_STOP_FILE):
            raise BufferError('emergency stop is on')
        if draft.get('status') != 'approved':
            raise BufferError('refused: draft is not approved')
        if not as_draft and not config.LIVE:
            raise BufferError('refused: live scheduling is off (SOCIAL_LIVE != 1)')
        inp = {'channelId': channel_id, 'text': draft['text'], 'schedulingType': 'automatic',
               'mode': 'customScheduled', 'dueAt': draft['due_at'], 'saveToDraft': bool(as_draft), 'assets': []}
        if image_url:
            inp['assets'] = [{'image': {'url': image_url, 'metadata': {'altText': draft.get('alt', '')[:1000]}}}]
        q = ('mutation($i: CreatePostInput!) { createPost(input: $i) { '
             '... on PostActionSuccess { post { id status dueAt } } ... on MutationError { message } } }')
        r = self.gql(q, {'i': inp})['createPost']
        if 'message' in r and 'post' not in r:
            raise BufferError(_redact(r['message']))
        return r['post']
