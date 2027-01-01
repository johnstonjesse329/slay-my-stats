"""The gamma feedback inbox against a local DynamoDB (moto), so the real conditions and
transactions run: numbering, +1 once per player, the conditional resolve, cursors, the
Gamma / Prod / Both merge, the throttle and the 403s.

    infra\\.venv\\Scripts\\python.exe -m unittest infra.tests.test_feedback

moto is a test-only install (infra/requirements-dev.txt), never in the Lambda bundle.
"""
import hashlib
import hmac
import json
import os
import sys
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

INFRA = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(INFRA / 'lambda' / 'ingest'), str(INFRA), str(INFRA.parent)]  # the repo root holds run.py
import feedback  # noqa: E402
import handler  # noqa: E402
import session  # noqa: E402
from slay_my_stats.feedback_stack import INDEXES, TABLE_NAME  # noqa: E402

REAL_PROFILE_SLUG = feedback._profile_slug  # setUp stubs the module's; this one is the real lookup

ADMIN, OTHER = '76561198000000001', '76561198000000002'


def note_id(i):
    return f"feedback/{9999999999 - i:010d}-{i:032x}.json"


class NameBatchTests(unittest.TestCase):
    """_prime resolves a response's names in one Steam call and remembers failures."""

    def setUp(self):
        self.calls = []
        known = {'1': 'Ann', '2': 'Bob'}

        def http(url):
            self.calls.append(url)
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if 'steamids' not in query:  # the profile XML fallback
                return ''
            ids = query['steamids'][0].split(',')
            return json.dumps({'response': {'players': [
                {'steamid': i, 'personaname': known[i]} for i in ids if i in known]}})

        for target in (patch.object(handler, '_http_get', http), patch.object(handler, '_steam_api_key', return_value='k'),
                       patch.object(feedback, '_profile_slug', return_value=None)):
            target.start()
            self.addCleanup(target.stop)
        feedback._NAMES.clear()
        feedback._NO_NAME.clear()
        self.addCleanup(feedback._NAMES.clear)
        self.addCleanup(feedback._NO_NAME.clear)

    def test_one_steam_call_for_every_author_and_resolver(self):
        notes = [{'author': '1'}, {'author': 2, 'resolved_by': '1'}, {'author': '1', 'resolved_by': '2'}]
        feedback._prime(notes)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(self.calls[0]).query)['steamids'], ['1,2'])
        named = [feedback._named(n) for n in notes]
        self.assertEqual(len(self.calls), 1)  # _named only reads the cache
        self.assertEqual([n['author_name'] for n in named], ['Ann', 'Bob', 'Ann'])
        self.assertEqual(named[1]['resolved_by_name'], 'Ann')

    def test_ids_the_batch_missed_use_the_single_lookup_and_failures_are_cached(self):
        feedback._prime([{'author': '1'}, {'author': '3'}])
        self.assertEqual(len(self.calls), 1 + 2)  # batch, then 3's API and profile XML
        self.assertNotIn('author_name', feedback._named({'author': '3'}))
        feedback._prime([{'author': '1'}, {'author': '3'}])
        feedback._steam_name('3')
        self.assertEqual(len(self.calls), 3)  # neither the hit nor the miss is asked again


class FeedbackTest(unittest.TestCase):
    def test_mod_report_uses_same_inbox_and_requires_ticket(self):
        body = {"steamId": OTHER, "ticket": "test-ticket", "comment": "Multi-hit undercount", "category": "bug",
                "modVersion": "v0.0.7-test.4", "fight": {"encounter": "ENCOUNTER.NIBBIT", "turn": 2,
                                                       "lastCard": "CARD.MULTI"}}
        event = self.event(body)
        event.update(rawPath="/mod/feedback", cookies=[])
        with patch.dict(os.environ, {"ENTRY": "mod", "FEEDBACK_ORIGIN": "https://gamma.test"}):
            with patch.object(handler, "verify_ticket", return_value=ADMIN):
                self.assertEqual(handler.lambda_handler(event, None)["statusCode"], 401)
                self.assertEqual(self.ids("scope=site"), [])
            with patch.object(handler, "verify_ticket", return_value=OTHER):
                response = handler.lambda_handler(event, None)
                self.assertEqual(response["statusCode"], 200, response["body"])
                self.assertEqual(json.loads(response["body"]), {"seq": 1})
                status, inbox = self.call(query="scope=site")
                self.assertEqual(status, 200)
                note, = inbox["notes"]
                self.assertEqual((note["author"], note["source"], note["mod_version"], note["seq"]),
                                 (OTHER, "mod", body["modVersion"], 1))
                self.assertEqual(note["target"]["fight"], body["fight"])
                self.assertNotIn("ticket", json.dumps(note))
                self.assertEqual(note["category"], "bug")

    def test_source_filter_keeps_legacy_site_notes_and_works_with_category(self):
        self.put(100, category="bug", source="mod")
        self.put(101, category="feature", source="mod")
        self.put(102, category="bug")
        self.put(103, category="bug", source="website")
        self.assertEqual(self.ids("source=mod&category=bug&status=open"), [note_id(100)])
        with patch.object(feedback, "PAGE_SIZE", 1):
            notes = self.every("source=website&category=bug&status=open")
            self.assertEqual(notes, [note_id(103), note_id(102)])
        self.assertEqual(self.call(query="source=unknown")[0], 400)

    def setUp(self):
        env = patch.dict(os.environ, {
            'SESSION_SECRET': 'test-secret', 'ALLOWED_STEAM_IDS': f'{ADMIN},{OTHER}',
            'ADMIN_STEAM_IDS': ADMIN, 'GAMMA_ORIGIN': 'https://gamma.test',
            'FEEDBACK_TABLE': TABLE_NAME, 'FEEDBACK_ENV': 'gamma', 'FEEDBACK_READ_ENVS': 'gamma,prod',
            'AWS_DEFAULT_REGION': 'us-west-2', 'AWS_ACCESS_KEY_ID': 'test', 'AWS_SECRET_ACCESS_KEY': 'test'})
        env.start()
        self.addCleanup(env.stop)
        session._secret = None
        self.addCleanup(setattr, session, '_secret', None)
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        self.db = boto3.client('dynamodb')
        attrs = [{'AttributeName': a, 'AttributeType': 'S'} for a in ['env', 'sk', *INDEXES.values()]]
        self.db.create_table(
            TableName=TABLE_NAME, BillingMode='PAY_PER_REQUEST', AttributeDefinitions=attrs,
            KeySchema=[{'AttributeName': 'env', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            GlobalSecondaryIndexes=[{'IndexName': name, 'Projection': {'ProjectionType': 'ALL'},
                                     'KeySchema': [{'AttributeName': 'env', 'KeyType': 'HASH'},
                                                   {'AttributeName': key, 'KeyType': 'RANGE'}]}
                                    for name, key in INDEXES.items()])
        names = patch.object(feedback, '_steam_name', return_value=None)
        names.start()
        self.addCleanup(names.stop)
        slugs = patch.object(feedback, '_profile_slug', return_value=None)
        slugs.start()
        self.addCleanup(slugs.stop)

    # --- helpers -------------------------------------------------------------------------

    def event(self, body=None, expiry=None, query='', steam=ADMIN):
        payload = f'{steam}.{expiry or int(time.time()) + 1000}'
        sig = hmac.new(b'test-secret', payload.encode(), hashlib.sha256).hexdigest()
        return {'cookies': [f'__Host-gamma={payload}.{sig}'],
                'headers': {'origin': 'https://gamma.test'},
                'requestContext': {'http': {'method': 'POST' if body else 'GET'}},
                'rawQueryString': query,
                'body': json.dumps(body) if body else ''}

    def call(self, body=None, **kw):
        response = feedback.handle(self.event(body, **kw))
        return response['statusCode'], json.loads(response['body'])

    def note(self, body=None, **kw):
        status, data = self.call(body, **kw)
        self.assertEqual(status, 200, data)
        return data['note']

    def ids(self, query, **kw):
        status, data = self.call(query=query, **kw)
        self.assertEqual(status, 200, data)
        return [n['id'] for n in data['notes']]

    def put(self, i, env='gamma', plus=0, **fields):
        """A stored note, as the migration or an earlier write left it."""
        note = {'id': note_id(i), 'seq': i, 'created': 100 + i, 'author': ADMIN, 'comment': f'n{i}',
                'path': '/a', 'target': {'kind': 'page', 'w': 12.5}, 'resolved': False, **fields}
        self.db.put_item(TableName=TABLE_NAME, Item=feedback.note_item(env, note, plus))
        return note['id']

    def stored(self, nid, env='gamma'):
        return self.db.get_item(TableName=TABLE_NAME, Key={'env': {'S': env}, 'sk': {'S': nid}})['Item']

    def every(self, query, **kw):
        """Every page of a view, following its cursor."""
        seen, cursor = [], None
        while True:
            q = query + ('&cursor=' + urllib.parse.quote(cursor) if cursor else '')
            status, data = self.call(query=q, **kw)
            self.assertEqual(status, 200, data)
            self.assertLessEqual(len(data['notes']), feedback.PAGE_SIZE)
            seen += [n['id'] for n in data['notes']]
            cursor = data['next']
            if not cursor:
                return seen

    # --- access --------------------------------------------------------------------------

    def test_direct_url_requires_valid_session(self):
        with patch('boto3.client') as client:
            self.assertEqual(feedback.handle({})['statusCode'], 401)
            self.assertEqual(feedback.handle(self.event(expiry=1))['statusCode'], 401)
            self.assertEqual(feedback.handle(self.event(steam='76561198000000009'))['statusCode'], 401)
            client.assert_not_called()

    def test_refuses_cross_origin_and_invalid_notes(self):
        event = self.event({'comment': 'hello', 'path': '/'})
        event['headers']['origin'] = 'https://elsewhere.test'
        self.assertEqual(feedback.handle(event)['statusCode'], 403)
        for body in [{'comment': ' ', 'path': '/'}, {'comment': 'x' * 4001, 'path': '/'},
                     {'comment': 'x', 'path': 'https://elsewhere.test'}, {'comment': 'x', 'path': '/\elsewhere.test'},
                     {'comment': 'x', 'path': '/	/elsewhere.test'}, {'action': 'resolve', 'id': '../secret'},
                     {'action': 'nope'}, ['not', 'an', 'object']]:
            self.assertEqual(self.call(body)[0], 400, body)
        self.assertEqual(self.db.scan(TableName=TABLE_NAME)['Count'], 0)

    # --- create --------------------------------------------------------------------------

    def test_create_and_list(self):
        note = self.note({'comment': ' Fix this ', 'path': '/u/test#runs', 'url': 'https://gamma.test/u/test#runs',
                          'target': {'kind': 'element', 'selector': '#runs', 'w': 10.25}})
        self.assertEqual((note['comment'], note['author'], note['url'], note['env']),
                         ('Fix this', ADMIN, 'https://gamma.test/u/test#runs', 'gamma'))
        self.assertEqual((note['seq'], note['plus_count'], note['plus_mine']), (1, 1, True))  # the author's +1
        self.assertNotIn('plus', note)
        status, data = self.call()
        self.assertEqual([n['id'] for n in data['notes']], [note['id']])
        self.assertEqual(data['notes'][0]['target']['w'], 10.25)  # fractions survive (kept as JSON)
        self.assertEqual((data['env'], data['envs'], data['admin'], data['me']), ('gamma', ['gamma', 'prod'], True, ADMIN))

    def test_numbers_continue_one_sequence_across_envs(self):
        self.db.put_item(TableName=TABLE_NAME, Item={'env': {'S': 'counter'}, 'sk': {'S': 'seq'}, 'value': {'N': '27'}})
        self.assertEqual(self.note({'comment': 'a', 'path': '/'})['seq'], 28)
        self.assertEqual(self.note({'comment': 'b', 'path': '/'})['seq'], 29)

    def test_notes_carry_steam_names_not_stored(self):
        with patch.object(feedback, '_steam_name', return_value='Jess'):
            note = self.note({'comment': 'Hi', 'path': '/', 'url': 'https://gamma.test/', 'target': {}})
        self.assertEqual(note['author_name'], 'Jess')
        self.assertNotIn('author_name', json.loads(self.stored(note['id'])['body']['S']))

    def test_author_page_only_for_a_published_profile_and_never_the_id(self):
        nid = self.put(1)
        with patch.object(feedback, '_profile_slug', side_effect=lambda steam, env=None: 'jess' if steam == ADMIN else None):
            _, data = self.call(None, query='scope=site&status=all', steam=ADMIN)
            self.assertEqual([n.get('author_page') for n in data['notes'] if n['id'] == nid], ['/u/jess'])
            _, data = self.call(None, query='scope=site&status=all', steam=OTHER)
            mine = [n for n in data['notes'] if n['id'] == nid][0]
            self.assertEqual(mine['author_page'], '/u/jess')
            self.assertNotIn(ADMIN, json.dumps(data))
        _, data = self.call(None, query='scope=site&status=all', steam=OTHER)
        self.assertNotIn('author_page', [n for n in data['notes'] if n['id'] == nid][0])

    def test_profile_slug_reads_the_bucket_of_the_notes_env(self):
        class Store:
            def __init__(self, bucket):
                self.bucket = bucket
                opened.append(bucket)

            def get(self, key):
                return (b'x',)

        opened = []
        own = Store('gamma-bucket')
        feedback._SLUGS.clear()
        feedback._STORES.clear()
        env = {'DATA_BUCKET': 'gamma-bucket', 'PROD_DATA_BUCKET': 'prod-bucket'}
        with patch.dict(os.environ, env), patch.object(handler, '_get_store', return_value=own),\
                patch.object(handler, 'S3Store', Store),\
                patch.object(handler, '_unpack', side_effect=lambda raw: {'slug': 'jess'}):
            self.assertEqual(REAL_PROFILE_SLUG('1', 'gamma'), 'jess')
            self.assertEqual(opened, ['gamma-bucket'])  # gamma notes: the Lambda's own store
            self.assertEqual(REAL_PROFILE_SLUG('1', 'prod'), 'jess')
            self.assertEqual(opened, ['gamma-bucket', 'prod-bucket'])  # prod notes: the prod bucket
            REAL_PROFILE_SLUG('1', 'prod')
            self.assertEqual(len(opened), 2)  # cached per bucket, store reused
            self.assertEqual(set(feedback._SLUGS), {('gamma-bucket', '1'), ('prod-bucket', '1')})
        with patch.dict(os.environ, {'DATA_BUCKET': 'prod-bucket'}, clear=False):
            os.environ.pop('PROD_DATA_BUCKET', None)
            with patch.object(handler, '_get_store', return_value=own), \
                    patch.object(handler, '_unpack', side_effect=lambda raw: {'slug': 'jess'}):
                feedback._SLUGS.clear()
                REAL_PROFILE_SLUG('2', 'prod')  # on prod itself, prod notes use DATA_BUCKET
                self.assertEqual(list(feedback._SLUGS), [('prod-bucket', '2')])

    def test_category_is_kept_and_checked(self):
        body = {'comment': 'x', 'path': '/'}
        for category in ('bug', 'feature', 'improvement', 'kudos'):
            self.assertEqual(self.note({**body, 'category': category})['category'], category)
        plain = self.note(body)
        self.assertNotIn('category', plain)
        self.assertNotIn('cat', self.stored(plain['id']))  # kept out of the type indexes
        self.assertEqual(self.call({**body, 'category': 'idea'})[0], 400)
        _, text = feedback.build_report([{'created': 100, 'author': '1234', 'comment': 'x', 'path': '/',
                                          'category': 'feature'}], 100, 'daily', 'https://gamma.test', 'Gamma')
        self.assertIn('[Feature request] x', text)

    def test_note_carries_the_full_page_url(self):
        path = '/u/test#detail/1794615305'
        body = {'comment': 'hello', 'path': path, 'target': {'kind': 'page'}}
        self.assertEqual(self.note(body)['url'], 'https://gamma.test' + path)  # older clients send no url
        self.assertEqual(self.note({**body, 'url': 'https://gamma.test' + path})['url'], 'https://gamma.test' + path)
        for url in ['https://elsewhere.test' + path, 'https://gamma.test.evil.test' + path,
                    'ftp://gamma.test' + path, {'href': path}]:
            self.assertEqual(self.call({**body, 'url': url})[0], 400, url)

    # --- reads ---------------------------------------------------------------------------

    def test_list_pages_and_scopes(self):
        made = [self.put(i, path='/a' if i % 2 else '/b') for i in range(30)]
        # +1 and throttle items share the partition and must never show as notes
        feedback._plus(self.db, TABLE_NAME, 'gamma', made[0], OTHER, True)
        feedback._throttle(self.db, TABLE_NAME, 'gamma', OTHER, False)
        status, first = self.call(query='scope=site')
        self.assertEqual((len(first['notes']), first['scope']), (feedback.PAGE_SIZE, 'site'))
        self.assertEqual(self.every('scope=site'), sorted(made))  # newest first, nothing twice
        page = self.every('scope=page&path=%2Fa')
        self.assertEqual(page, sorted(m for i, m in enumerate(made) if i % 2))
        self.assertEqual(self.call(query='scope=nope')[0], 400)
        self.assertEqual(self.call(query='scope=page')[0], 400)

    def test_cursors_are_checked_strictly(self):
        for i in range(30):
            self.put(i)
        good = self.call(query='scope=site')[1]['next']
        def forged(plain):
            import base64
            return urllib.parse.quote(base64.urlsafe_b64encode(json.dumps(plain).encode()).decode())
        key = {'env': 'gamma', 'sk': note_id(5)}
        for cursor in ['../raw', 'e30=', forged([]), forged({'prod': key | {'env': 'prod'}}),
                       forged({'gamma': {**key, 'extra': 'x'}}), forged({'gamma': {**key, 'sk': 'vote#x'}}),
                       forged({'gamma': {**key, 'env': 'prod'}}), forged({'counter': None})]:
            self.assertEqual(self.call(query='scope=site&cursor=' + cursor)[0], 400, cursor)
        # an index cursor must match its own index
        status_cursor = forged({'gamma': {**key, 'st': 'open#' + note_id(6)}})
        self.assertEqual(self.call(query='scope=site&status=open&cursor=' + status_cursor)[0], 400)
        self.assertEqual(self.call(query='scope=site&cursor=' + urllib.parse.quote(good))[0], 200)
        self.assertEqual(self.call(query='scope=site&status=open&cursor=' + urllib.parse.quote(good))[0], 400)

    def test_environment_filter_and_both_merge(self):
        gamma = [self.put(i) for i in range(0, 40, 2)]
        prod = [self.put(i, env='prod') for i in range(1, 40, 2)]
        self.assertEqual(self.every('scope=site'), sorted(gamma))  # default: the write env
        self.assertEqual(self.every('scope=site&env=prod'), sorted(prod))
        both = self.every('scope=site&env=both')
        self.assertEqual(both, sorted(gamma + prod))  # merged newest first, no skips or repeats
        status, data = self.call(query='scope=site&env=both')
        self.assertEqual({n['env'] for n in data['notes']}, {'gamma', 'prod'})
        self.assertEqual(self.call(query='scope=site&env=nope')[0], 400)
        with patch.dict(os.environ, {'FEEDBACK_READ_ENVS': 'gamma'}):  # prod's own Lambda never reads gamma
            self.assertEqual(self.call(query='scope=site&env=prod')[0], 400)
            self.assertEqual(self.every('scope=site&env=both'), sorted(gamma))

    def test_both_merge_when_one_env_runs_out(self):
        gamma = [self.put(i) for i in range(30)]
        prod = [self.put(100 + i, env='prod') for i in range(3)]  # older than every gamma note
        self.assertEqual(self.every('scope=site&env=both'), sorted(gamma + prod))

    def test_filters_by_status_and_category(self):
        kinds = ['bug', 'feature', 'improvement', None]
        for i in range(8):
            extra = {'category': kinds[i % 4]} if kinds[i % 4] else {}
            self.put(i, resolved=i % 2 == 0, **extra)
        def ask(query):
            return [json.loads(self.stored(nid)['body']['S']) for nid in self.ids(query)]
        self.assertEqual(len(ask('scope=site')), 8)
        self.assertEqual({n['resolved'] for n in ask('scope=site&status=open')}, {False})
        self.assertEqual(len(ask('scope=site&status=resolved')), 4)
        self.assertEqual({n.get('category') for n in ask('scope=site&category=bug')}, {'bug'})
        both = ask('scope=site&status=open&category=feature')
        self.assertEqual([(n['resolved'], n['category']) for n in both], [(False, 'feature')] * 2)
        page = ask('scope=page&path=%2Fa&status=resolved&category=bug')
        self.assertEqual([(n['resolved'], n['category']) for n in page], [(True, 'bug')] * 2)
        self.assertEqual(self.call(query='scope=site&status=nope')[0], 400)
        self.assertEqual(self.call(query='scope=site&category=nope')[0], 400)

    def test_a_feedback_link_finds_its_note_in_any_readable_env(self):
        nid = self.put(3, env='prod')
        status, data = self.call(query='id=' + urllib.parse.quote(nid))
        self.assertEqual([(n['id'], n['env']) for n in data['notes']], [(nid, 'prod')])
        self.assertEqual(self.call(query='id=' + urllib.parse.quote(note_id(4)))[1]['notes'], [])
        self.assertEqual(self.call(query='id=../x')[0], 400)

    def test_all_notes_is_only_notes(self):
        nid = self.put(1)
        self.put(2, env='prod')
        feedback._plus(self.db, TABLE_NAME, 'gamma', nid, OTHER, True)
        feedback._throttle(self.db, TABLE_NAME, 'gamma', OTHER, True)
        self.assertEqual([n['id'] for n in feedback.all_notes(self.db, TABLE_NAME, 'gamma')], [nid])

    # --- +1 ------------------------------------------------------------------------------

    def test_plus_one_is_one_per_player_and_exact(self):
        nid = self.put(1, plus=1)  # the author's
        def plus(on, steam=OTHER):
            return self.note({'action': 'plus', 'id': nid, 'on': on}, steam=steam)
        self.assertEqual((plus(True)['plus_count'], plus(True)['plus_count']), (2, 2))  # a repeat changes nothing
        mine = self.call(query='scope=site', steam=ADMIN)[1]['notes'][0]
        self.assertEqual((mine['plus_count'], mine['plus_mine']), (2, False))  # ADMIN's vote isn't an item here
        self.assertNotIn('plus', mine)
        gone = plus(False)
        self.assertEqual((gone['plus_count'], gone['plus_mine']), (1, False))
        self.assertEqual(plus(False)['plus_count'], 1)
        missing = self.call({'action': 'plus', 'id': note_id(9), 'on': True})
        self.assertEqual(missing[0], 404)
        self.assertNotIn('Item', self.db.get_item(TableName=TABLE_NAME, Key=feedback.vote_key('gamma', note_id(9), ADMIN)))

    def test_prod_notes_are_read_only_from_gamma(self):
        nid = self.put(1, env='prod')
        for body in ({'action': 'plus', 'id': nid, 'on': True, 'env': 'prod'},
                     {'action': 'edit', 'id': nid, 'env': 'prod', 'comment': 'new text'},
                     {'action': 'resolve', 'id': nid, 'env': 'prod', 'resolved': True, 'outcome': 'declined', 'close_note': 'x'},
                     {'action': 'backlog', 'id': nid, 'env': 'prod', 'on': True}):
            self.assertEqual(self.call(body)[0], 403, body)
        # without env, the write env is meant: no gamma note by that id
        self.assertEqual(self.call({'action': 'plus', 'id': nid, 'on': True})[0], 404)
        self.assertEqual(self.stored(nid, 'prod')['plus_count'], {'N': '0'})

    def test_the_author_can_edit_only_the_comment(self):
        nid = self.put(1, plus=3, author=OTHER, category='bug', resolved=True,
                       outcome='done', close_note='fixed', resolved_by=ADMIN, history=[{'close_note': 'earlier'}])
        saved = self.stored(nid)
        body = {'action': 'edit', 'id': nid, 'comment': '  new\ntext  ', 'path': '/new',
                'category': 'kudos', 'author': ADMIN, 'plus_count': 0, 'resolved': False}
        self.assertEqual(self.call(body)[0], 403)  # even an admin cannot edit someone else's note
        self.assertEqual(self.stored(nid), saved)
        for bad in (' ', 'x' * 4001, 3, None):
            self.assertEqual(self.call({**body, 'comment': bad}, steam=OTHER)[0], 400)
        note = self.note(body, steam=OTHER)
        self.assertEqual(note['comment'], 'new\ntext')
        saved_body = json.loads(saved.pop('body')['S'])
        edited = self.stored(nid)
        self.assertEqual(json.loads(edited.pop('body')['S']), {**saved_body, 'comment': 'new\ntext'})
        self.assertEqual(edited, saved)

    def test_inbox_hydrates_fresh_text_and_votes_when_an_index_lags(self):
        nid = self.put(1, plus=1)
        moved = self.put(2)
        old = [feedback._from_item(self.stored(note)) for note in (nid, moved)]
        self.note({'action': 'edit', 'id': nid, 'comment': 'updated'})
        self.note({'action': 'plus', 'id': nid, 'on': True})
        self.note({'action': 'backlog', 'id': moved, 'on': True})
        with patch.object(feedback, '_read', return_value=(old, 'cursor')):
            status, data = self.call(query='scope=page&path=%2Fa&status=open')
        self.assertEqual((status, data['next']), (200, 'cursor'))
        self.assertEqual([note['id'] for note in data['notes']], [nid])
        note = data['notes'][0]
        self.assertEqual((note['comment'], note['plus_count'], note['plus_mine']), ('updated', 2, True))

    # --- resolve / backlog ---------------------------------------------------------------

    def resolve(self, nid, steam=ADMIN, **fields):
        status, data = self.call({'action': 'resolve', 'id': nid, **fields}, steam=steam)
        return status, data.get('note')

    def test_resolution_is_recorded_and_indexed(self):
        nid = self.put(1, category='bug')
        status, note = self.resolve(nid, resolved=True, outcome='done', close_note=' Fixed the tip. ', resolved_in='https://github.com/johnstonjesse329/slay-my-stats/commit/ABC1234')
        self.assertEqual(status, 200)
        self.assertEqual((note['resolved_by'], note['close_note'], note['resolved_in'], note['outcome']),
                         (ADMIN, 'Fixed the tip.', 'https://github.com/johnstonjesse329/slay-my-stats/commit/abc1234', 'done'))
        self.assertIsInstance(note['resolved_at'], int)
        self.assertEqual(self.ids('scope=site&status=open'), [])
        self.assertEqual(self.ids('scope=site&status=resolved&category=bug'), [nid])

    def test_mod_repo_commit_url_is_accepted(self):
        url = 'https://github.com/johnstonjesse329/slay-my-stats-mod/commit/0E47AC3'
        _, note = self.resolve(self.put(1), resolved=True, outcome='done', close_note='x', resolved_in=url)
        self.assertEqual(note['resolved_in'], url.lower().replace('johnstonjesse329', 'johnstonjesse329'))

    def test_kudos_closes_as_done_without_a_note(self):
        status, note = self.resolve(self.put(1, category='kudos'), resolved=True, outcome='done')
        self.assertEqual((status, note['resolved'], note['outcome'], note['close_note']), (200, True, 'done', ''))
        status, _ = self.resolve(self.put(2, category='bug'), resolved=True, outcome='done')
        self.assertEqual(status, 400)

    def test_a_refused_resolve_says_what_is_missing(self):
        nid = self.put(1)
        cases = [
            ({'outcome': 'done', 'resolved_in': 'https://github.com/johnstonjesse329/slay-my-stats/commit/abc1234'}, 'Done needs a note on what changed.'),
            ({'outcome': 'done', 'close_note': 'x', 'resolved_in': 'not-a-hash'}, 'Paste the GitHub commit URL'),
            ({'outcome': 'declined'}, 'Declined needs a note saying why.'),
            ({'outcome': 'duplicate', 'duplicate_of': 'FB-3'}, 'Duplicate needs the id of the note it repeats.'),
            ({'outcome': 'shrug'}, 'That change could not be saved.'),
        ]
        for fields, message in cases:
            status, data = self.call({'action': 'resolve', 'id': nid, 'resolved': True, **fields})
            self.assertEqual(status, 400, fields)
            self.assertTrue(data['message'].startswith(message), (fields, data['message']))
        self.assertIn('1–4000', self.call({'comment': ''})[1]['message'])
        self.assertEqual(self.ids('scope=site&status=open'), [nid])
        status, note = self.resolve(nid, resolved=True, outcome='done', close_note='Works now.')
        self.assertEqual((status, note['outcome'], note['resolved_in']), (200, 'done', ''))

    def test_only_admins_resolve_or_backlog(self):
        nid = self.put(1)
        self.assertEqual(self.resolve(nid, steam=OTHER, resolved=True, outcome='declined', close_note='x')[0], 403)
        self.assertEqual(self.call({'action': 'backlog', 'id': nid, 'on': True}, steam=OTHER)[0], 403)
        self.assertEqual(self.call(query='scope=site', steam=OTHER)[1]['admin'], False)
        self.assertEqual(self.note({'action': 'plus', 'id': nid, 'on': True}, steam=OTHER)['plus_count'], 1)

    def test_only_admins_see_other_players_steam_ids(self):
        nid = self.note({'comment': 'mine', 'path': '/'})['id']  # by ADMIN
        theirs = self.call(query='scope=site', steam=OTHER)[1]['notes'][0]
        self.assertNotIn(ADMIN, json.dumps(theirs))
        again = self.call(query='scope=site', steam=OTHER)[1]['notes'][0]
        self.assertEqual(theirs['author'], again['author'])  # one person stays one tag
        own = self.note({'comment': 'yours', 'path': '/'}, steam=OTHER)
        self.assertEqual(own['author'], OTHER)
        self.assertNotIn(ADMIN, json.dumps(self.note({'action': 'plus', 'id': nid, 'on': True}, steam=OTHER)))
        self.assertEqual({n['author'] for n in self.call(query='scope=site')[1]['notes']}, {ADMIN, OTHER})
        # Backlog, resolution and reopen history all name the admin; none of it reaches OTHER.
        self.resolve(nid, resolved=True, outcome='declined', close_note='x')
        self.resolve(nid, resolved=False)
        self.resolve(nid, resolved=True, outcome='declined', close_note='y')
        seen = json.dumps(self.call(query='id=' + nid, steam=OTHER)[1])
        self.assertNotIn(ADMIN, seen)
        self.assertEqual(self.call(query='id=' + nid)[1]['notes'][0]['history'][0]['reopened_by'], ADMIN)
        parked = self.note({'comment': 'later', 'path': '/'})['id']
        self.call({'action': 'backlog', 'id': parked, 'on': True})
        self.assertEqual(self.call(query='id=' + parked)[1]['notes'][0]['backlog']['by'], ADMIN)
        self.assertNotIn(ADMIN, json.dumps(self.call(query='id=' + parked, steam=OTHER)[1]))

    def test_reopen_keeps_the_resolution_in_history(self):
        nid = self.put(1)
        self.resolve(nid, resolved=True, outcome='done', close_note='done', resolved_in='https://github.com/johnstonjesse329/slay-my-stats-mod/commit/abc1234')
        _, reopened = self.resolve(nid, resolved=False)
        self.assertFalse(reopened['resolved'])
        self.assertNotIn('close_note', reopened)
        self.assertEqual([(h['outcome'], h['close_note'], h['reopened_by']) for h in reopened['history']],
                         [('done', 'done', ADMIN)])
        self.resolve(nid, resolved=True, outcome='declined', close_note='really done')
        _, again = self.resolve(nid, resolved=False)
        self.assertEqual([h['close_note'] for h in again['history']], ['done', 'really done'])

    def test_second_resolve_does_not_overwrite_the_first(self):
        nid = self.put(1)
        self.resolve(nid, resolved=True, outcome='declined', close_note='first')
        _, twice = self.resolve(nid, resolved=True, outcome='declined', close_note='second')
        self.assertEqual(twice['close_note'], 'first')

    def test_a_concurrent_change_is_a_conflict_not_an_overwrite(self):
        nid = self.put(1)
        def meanwhile(note):  # another reviewer resolves it between the read and the write
            self.db.update_item(TableName=TABLE_NAME, Key={'env': {'S': 'gamma'}, 'sk': {'S': nid}},
                                UpdateExpression='SET st = :s', ExpressionAttributeValues={':s': {'S': 'resolved#' + nid}})
            note['backlog'] = {'by': ADMIN}
            return True
        with self.assertRaises(feedback.Refused) as refused:
            feedback._change(self.db, TABLE_NAME, 'gamma', nid, ADMIN, meanwhile)
        self.assertEqual(refused.exception.status, 409)
        self.assertNotIn('backlog', json.loads(self.stored(nid)['body']['S']))

    def test_a_concurrent_comment_edit_conflicts_even_when_the_state_is_unchanged(self):
        nid = self.put(1)
        def meanwhile(note):
            self.note({'action': 'edit', 'id': nid, 'comment': 'committed first'})
            note['comment'] = 'stale'
            return True
        with self.assertRaises(feedback.Refused) as refused:
            feedback._change(self.db, TABLE_NAME, 'gamma', nid, ADMIN, meanwhile)
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(json.loads(self.stored(nid)['body']['S'])['comment'], 'committed first')

    def test_resolve_keeps_a_plus_count_that_moved(self):
        nid = self.put(1, plus=1)
        self.note({'action': 'plus', 'id': nid, 'on': True}, steam=OTHER)
        _, note = self.resolve(nid, resolved=True, outcome='declined', close_note='no')
        self.assertEqual(note['plus_count'], 2)

    def test_bad_resolution_fields_are_refused(self):
        nid, other = self.put(1), note_id(2)
        for fields in ({'outcome': 'done', 'close_note': 'x', 'resolved_in': 'not a commit'},
                       {'outcome': 'declined', 'close_note': 'x' * 2001}, {'outcome': 'declined', 'close_note': 5},
                       {}, {'outcome': 'wontfix', 'close_note': 'x'},
                       {'outcome': 'done', 'close_note': 'x', 'resolved_in': 'abc1234'},  # a bare hash is no longer accepted
                       {'outcome': 'done', 'close_note': 'x', 'resolved_in': 'https://github.com/someone/slay-my-stats/commit/abc1234'},
                       {'outcome': 'done', 'close_note': 'x', 'resolved_in': 'https://evil.example/johnstonjesse329/slay-my-stats/commit/abc1234'},
                       {'outcome': 'done', 'resolved_in': 'https://github.com/johnstonjesse329/slay-my-stats/commit/abc1234'},  # done without a commit is fine
                       {'outcome': 'declined'}, {'outcome': 'declined', 'close_note': '  '},
                       {'outcome': 'duplicate'}, {'outcome': 'duplicate', 'duplicate_of': '../secret'}):
            self.assertEqual(self.resolve(nid, resolved=True, **fields)[0], 400, fields)
        status, note = self.resolve(nid, resolved=True, outcome='duplicate', duplicate_of=other)
        self.assertEqual((status, note['duplicate_of'], note['resolved_in']), (200, other, ''))
        self.assertEqual(self.resolve(note_id(7), resolved=True, outcome='declined', close_note='x')[0], 404)

    def test_backlog_is_an_open_state_with_its_own_filter(self):
        nid = self.put(1)
        note = self.note({'action': 'backlog', 'id': nid, 'on': True, 'reason': 'after the map work'})
        self.assertEqual(note['backlog']['reason'], 'after the map work')
        self.assertEqual((self.ids('scope=site&status=open'), self.ids('scope=site&status=backlog')), ([], [nid]))
        self.assertNotIn('backlog', self.note({'action': 'backlog', 'id': nid, 'on': False}))
        self.assertEqual(self.ids('scope=site&status=open'), [nid])
        self.assertEqual(self.call({'action': 'backlog', 'id': nid, 'on': True, 'reason': 'x' * 501})[0], 400)
        self.note({'action': 'backlog', 'id': nid, 'on': True})
        closed = self.resolve(nid, resolved=True, outcome='declined', close_note='no')[1]
        self.assertNotIn('backlog', closed)
        self.assertEqual(self.ids('scope=site&status=backlog'), [])

    # --- throttle (FB-24) ----------------------------------------------------------------

    def test_new_notes_are_capped_per_hour(self):
        for i in range(feedback.RATE_NOTES):
            self.note({'comment': f'n{i}', 'path': '/'}, steam=OTHER)
        status, data = self.call({'comment': 'one more', 'path': '/'}, steam=OTHER)
        self.assertEqual(status, 429, data)
        self.assertEqual(len(feedback.all_notes(self.db, TABLE_NAME, 'gamma')), feedback.RATE_NOTES)
        self.note({'comment': 'mine', 'path': '/'}, steam=ADMIN)  # each player has their own count
        nid = self.ids('scope=site')[0]
        self.note({'action': 'plus', 'id': nid, 'on': True}, steam=OTHER)  # other writes still go

    def test_all_writes_are_capped_per_hour(self):
        nid = self.put(1)
        for i in range(feedback.RATE_WRITES):
            self.note({'action': 'plus', 'id': nid, 'on': i % 2 == 0}, steam=OTHER)
        self.assertEqual(self.call({'action': 'plus', 'id': nid, 'on': True}, steam=OTHER)[0], 429)
        self.assertEqual(self.stored(nid)['plus_count'], {'N': '0'})
        hour = int(time.time() // 3600)
        rate = self.stored(f'rate#{OTHER}#{hour}')
        self.assertEqual(int(rate['expires']['N']), (hour + 25) * 3600)  # TTL clears it


    # --- migration from S3 ---------------------------------------------------------------

    def test_migration_copies_once_and_only_raises_the_counter(self):
        sys.path.insert(0, str(INFRA.parent / 'tools'))
        import feedback_migrate
        s3 = boto3.client('s3')
        s3.create_bucket(Bucket='old', CreateBucketConfiguration={'LocationConstraint': 'us-west-2'})
        def s3_note(i, **extra):
            note = {'id': note_id(i), 'seq': i, 'created': 100 + i, 'author': ADMIN, 'comment': f'n{i}',
                    'path': '/a', 'target': {'w': 1.5}, 'resolved': False, **extra}
            s3.put_object(Bucket='old', Key=note['id'], Body=json.dumps(note).encode())
        s3_note(2, plus=[OTHER, ADMIN, OTHER])
        s3_note(3, resolved=True, outcome='declined', close_note='no', history=[{'outcome': 'done'}])
        s3.put_object(Bucket='old', Key='feedback/stray.txt', Body=b'x')
        run = lambda apply: feedback_migrate.migrate(s3, self.db, apply, bucket='old', table=TABLE_NAME, out=lambda *_: None)
        self.assertEqual(run(False), (2, 0, []))
        self.assertEqual(self.db.scan(TableName=TABLE_NAME)['Count'], 0)  # a dry run writes nothing
        self.assertEqual(run(True), (2, 0, []))
        voted = self.call(query='id=' + urllib.parse.quote(note_id(2)), steam=OTHER)[1]['notes'][0]
        self.assertEqual((voted['plus_count'], voted['plus_mine'], voted['seq']), (2, True, 2))
        self.assertNotIn('plus', json.loads(self.stored(note_id(2))['body']['S']))  # voters never sent
        closed = self.call(query='id=' + urllib.parse.quote(note_id(3)))[1]['notes'][0]
        self.assertEqual((closed['outcome'], closed['history']), ('declined', [{'outcome': 'done'}]))
        self.assertEqual(self.ids('scope=site&status=resolved'), [note_id(3)])
        self.assertEqual(self.note({'comment': 'new', 'path': '/'})['seq'], 4)  # continues after the highest
        s3_note(5)
        self.resolve(note_id(2), resolved=True, outcome='declined', close_note='x')  # changed on gamma meanwhile
        self.assertEqual(run(True), (1, 2, ['FB-2']))  # only the new one; the changed one is listed, kept
        self.assertTrue(json.loads(self.stored(note_id(2))['body']['S'])['resolved'])
        counter = lambda: self.db.get_item(TableName=TABLE_NAME, Key={'env': {'S': 'counter'}, 'sk': {'S': 'seq'}})['Item']['value']['N']
        self.assertEqual(counter(), '5')
        self.db.put_item(TableName=TABLE_NAME, Item={'env': {'S': 'counter'}, 'sk': {'S': 'seq'}, 'value': {'N': '40'}})
        run(True)
        self.assertEqual(counter(), '40')  # never lowered

    # --- emails --------------------------------------------------------------------------

    def test_feedback_emails(self):
        now, day = 1_800_000_000, 86400
        def note(created, **extra):
            return {'created': created, 'author': ADMIN, 'comment': 'c', 'path': '/p', 'resolved': False, **extra}
        notes = [note(now - 100), note(now - 3 * day), note(now - 20 * day),
                 note(now - 10 * day, resolved=True, resolved_at=now - 2 * day),
                 note(now - 10 * day, resolved=True, resolved_at=now - 9 * day)]
        subject, body = feedback.build_report(notes, now, 'daily', 'https://gamma.test', 'Gamma')
        self.assertEqual(subject, 'Gamma feedback: 1 new, 3 open')
        self.assertIn('https://gamma.test/p', body)
        self.assertIsNone(feedback.build_report(notes[2:], now, 'daily', 'https://gamma.test', 'Gamma'))
        subject, body = feedback.build_report(notes, now, 'weekly', 'https://gamma.test', 'Gamma')
        self.assertEqual(subject, 'Gamma feedback, this week: 3 open, 2 in, 1 resolved')
        self.assertIn('Still open:', body)
        self.assertEqual(feedback.build_report([], now, 'weekly', 'https://gamma.test', 'Gamma')[0],
                         'Gamma feedback, this week: 0 open, 0 in, 0 resolved')

    def test_daily_new_leaves_out_resolved_notes(self):
        now, day = 1_800_000_000, 86400
        def note(seq, created, **extra):
            return {'created': created, 'author': ADMIN, 'comment': 'c', 'path': '/p', 'seq': seq,
                    'resolved': False, **extra}
        closed = note(1, now - day + 60, resolved=True, resolved_at=now - day + 70, outcome='done')
        notes = [closed, note(2, now - 100), note(3, now - 2 * day)]
        data = feedback.report_data(notes, now, 'daily', 'https://g.test', 'Gamma')
        self.assertEqual((data['new'], [r['seq'] for r in data['rows']], data['resolved']), (1, [2], 1))
        # Only a closed note came in: a quiet day, nothing sent.
        self.assertIsNone(feedback.report_data([closed], now, 'daily', 'https://g.test', 'Gamma'))
        # The weekly count of what came in still includes it.
        self.assertEqual(feedback.report_data(notes, now, 'weekly', 'https://g.test', 'Gamma')['new'], 3)

    def test_prod_preview_lists_the_most_recently_touched(self):
        now, day = 1_800_000_000, 86400
        notes = [{'created': now - (30 - i) * day, 'author': ADMIN, 'comment': f'n{i}', 'path': '/',
                  'seq': i, 'resolved': False} for i in range(14)]
        notes[0]['history'] = [{'reopened_at': now - 100}]  # oldest filed, reopened last
        notes[1]['backlog'] = {'at': now - 50}  # backlogged notes aren't open
        self.assertEqual(feedback.touched(notes[0]), now - 100)
        data = feedback.report_data(notes, now, 'weekly', 'https://prod.test', 'Prod', preview=10)
        self.assertEqual(data['listed'], 'recent')
        self.assertEqual([r['seq'] for r in data['rows']], [0, 13, 12, 11, 10, 9, 8, 7, 6, 5])
        self.assertEqual(data['more'], 3)
        _, body = feedback.build_report(notes, now, 'weekly', 'https://prod.test', 'Prod', preview=10)
        self.assertIn('Open, most recently touched:', body)
        self.assertIn('…and 3 more open', body)
        # Without a preview (gamma), every open note, oldest first.
        data = feedback.report_data(notes, now, 'weekly', 'https://gamma.test', 'Gamma')
        self.assertEqual([r['seq'] for r in data['rows']], [0] + list(range(2, 14)))
        self.assertEqual(data['more'], 0)

    def test_morning_email_carries_both_sites(self):
        import handler
        monday, day = 1_799_020_800 + 13 * 3600, 86400  # Monday 2027-01-04, 13:00 UTC
        self.assertEqual(time.gmtime(monday).tm_wday, 0)
        notes = {'prod': [{'created': monday - 3 * day, 'author': ADMIN, 'comment': 'p', 'path': '/'}], 'gamma': []}
        sites = 'prod=https://prod.test,gamma=https://gamma.test'
        with patch.dict(os.environ, {'FEEDBACK_DIGEST_SITES': sites}):
            # Tuesday: prod's note is three days old, gamma has none, so nothing to add.
            self.assertEqual(handler.feedback_sections(monday + day, notes.get), [])
            # Monday: the weekly counts for both, even when nothing came in.
            sections = handler.feedback_sections(monday, notes.get)
        self.assertEqual([h for h, _ in sections], ['Prod feedback, this week: 1 open, 1 in, 0 resolved',
                                                     'Gamma feedback, this week: 0 open, 0 in, 0 resolved'])
        self.assertIn('https://prod.test/', sections[0][1])
        sent = []
        with patch.object(handler, 'build_digest', return_value=('Uploads', 'body')), \
                patch.object(handler, '_get_store'), \
                patch.object(handler, '_alert', side_effect=lambda *a: sent.append(a)), \
                patch.object(handler, 'workshop_report', return_value={'items': [], 'failed': [], 'found': {}, 'state': None}), \
                patch.object(handler, 'feedback_sections', return_value=sections), \
                patch.object(handler.spirenet, 'rows', return_value=[]), \
                patch.object(handler, '_live_deployed', side_effect=OSError):
            handler.digest_handler({}, None)
        subject, body = sent[0]
        self.assertTrue(subject.startswith('Uploads | Prod feedback, this week'))
        self.assertIn('\n\nGamma feedback, this week: 0 open, 0 in, 0 resolved\n---', body)

    # --- replies, follows, unread --------------------------------------------------------

    def reply(self, nid, comment='Thanks', steam=OTHER, **extra):
        return self.call({'action': 'reply', 'id': nid, 'comment': comment, **extra}, steam=steam)

    def aged(self, nid, steam):
        """Back-date the follower's `seen`, so activity in the same second still counts as newer."""
        feedback.follow(self.db, TABLE_NAME, 'gamma', steam, nid, seen=1)

    def unread(self, steam):
        status, data = self.call(query='unread=1', steam=steam)
        self.assertEqual(status, 200, data)
        self.assertEqual(data['unread'], len(data['ids']))
        return data['ids']

    def test_non_admin_can_reply_and_it_is_masked(self):
        nid = self.put(1)
        status, data = self.reply(nid, ' Same here ')
        self.assertEqual(status, 200, data)
        self.assertEqual((data['reply']['comment'], data['reply']['author'], data['note']['reply_count']),
                         ('Same here', OTHER, 1))
        self.assertRegex(data['reply']['id'], feedback.REPLY_ID)
        self.assertGreater(data['note']['activity'], 0)
        self.assertNotIn('activity_by', data['note'])
        self.assertNotIn('_by', json.dumps(data))

    def test_reply_length_and_missing_note(self):
        nid = self.put(1)
        self.assertEqual(self.reply(nid, '  ')[0], 400)
        self.assertEqual(self.reply(nid, 'x' * 2001)[0], 400)
        self.assertEqual(self.reply(nid, 'x' * 2000)[0], 200)
        self.assertEqual(self.reply(note_id(99))[0], 404)
        self.assertEqual(self.reply(nid, 'hi', env='prod')[0], 403)
        self.assertEqual(self.call({'action': 'reply', 'id': nid, 'comment': 5}, steam=OTHER)[0], 400)
        self.assertEqual(feedback.add_reply(self.db, TABLE_NAME, 'gamma', OTHER, nid, 'direct')['comment'], 'direct')

    def test_reply_rate_limit(self):
        nid = self.put(1)
        with patch.object(feedback, 'RATE_REPLIES', 2):
            self.assertEqual(self.reply(nid)[0], 200)
            self.assertEqual(self.reply(nid)[0], 200)
            self.assertEqual(self.reply(nid)[0], 429)
            self.assertEqual(self.reply(nid, steam=ADMIN)[0], 200)  # per player

    def test_hide_is_admin_only_and_blanks_the_comment_for_others(self):
        nid = self.put(1)
        rid = self.reply(nid, 'rude')[1]['reply']['id']
        self.assertEqual(self.call({'action': 'hide', 'reply': rid, 'hidden': True}, steam=OTHER)[0], 403)
        self.assertEqual(self.call({'action': 'hide', 'reply': 'reply#nope', 'hidden': True})[0], 400)
        missing = rid[:-8] + '00000000'
        self.assertEqual(self.call({'action': 'hide', 'reply': missing, 'hidden': True})[0], 404)
        status, data = self.call({'action': 'hide', 'reply': rid, 'hidden': True})
        self.assertEqual((status, data['reply']['hidden'], data['reply']['hidden_by']), (200, True, ADMIN))
        _, as_other = self.call(query=f'id={urllib.parse.quote(nid)}', steam=OTHER)
        hidden, = as_other['replies']
        self.assertEqual((hidden['comment'], hidden['hidden'], hidden['id'], hidden['author']), ('', True, rid, OTHER))
        self.assertNotIn(ADMIN, json.dumps(as_other['replies']))
        _, as_admin = self.call(query=f'id={urllib.parse.quote(nid)}')
        self.assertEqual(as_admin['replies'][0]['comment'], 'rude')
        _, data = self.call({'action': 'hide', 'reply': rid, 'hidden': False})
        self.assertNotIn('hidden', data['reply'])
        self.assertEqual(self.call(query=f'id={urllib.parse.quote(nid)}', steam=OTHER)[1]['replies'][0]['comment'], 'rude')

    def test_replies_come_oldest_first_with_the_note(self):
        nid = self.put(1)
        for i, now in enumerate((300, 100, 200)):
            feedback.add_reply(self.db, TABLE_NAME, 'gamma', OTHER, nid, f'r{now}', now=now)
        _, data = self.call(query=f'id={urllib.parse.quote(nid)}')
        self.assertEqual([r['comment'] for r in data['replies']], ['r100', 'r200', 'r300'])
        self.assertEqual(data['notes'][0]['reply_count'], 3)
        self.assertEqual(feedback.replies(self.db, TABLE_NAME, 'gamma', nid)[0]['comment'], 'r100')
        other = self.put(2)
        self.assertEqual(feedback.replies(self.db, TABLE_NAME, 'gamma', other), [])
        self.assertEqual(self.call(query=f'id={urllib.parse.quote(other)}')[1]['replies'], [])

    def test_unread_after_someone_elses_reply_until_seen(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=OTHER)['id']
        self.assertEqual(self.unread(OTHER), [])
        self.aged(mine, OTHER)
        self.reply(mine, 'hello', steam=ADMIN)
        self.assertEqual(self.unread(OTHER), [mine])
        note = self.call(query='scope=site', steam=OTHER)[1]['notes'][0]
        self.assertEqual((note['following'], note['unread']), (True, True))
        self.assertEqual(self.unread(ADMIN), [])  # the replier's own reply
        self.assertEqual(self.call(query='scope=site')[1]['notes'][0]['unread'], False)
        status, data = self.call({'action': 'seen', 'id': mine}, steam=OTHER)
        self.assertEqual((status, data['note']['unread']), (200, False))
        self.assertEqual(self.unread(OTHER), [])
        self.assertEqual(self.call({'action': 'seen', 'id': note_id(77)}, steam=OTHER)[0], 404)

    def test_a_new_note_is_unread_for_the_admin_until_opened(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=OTHER)['id']
        self.assertEqual(self.unread(ADMIN), [mine])
        self.assertEqual(self.unread(OTHER), [])
        status, data = self.call(query='unread=1&notes=1', steam=ADMIN)
        self.assertEqual((status, data['unread'], [n['id'] for n in data['notes']]), (200, 1, [mine]))
        self.assertEqual(self.call({'action': 'seen', 'id': mine})[0], 200)
        self.assertEqual(self.unread(ADMIN), [])
        self.aged(mine, OTHER)
        self.aged(mine, ADMIN)
        self.reply(mine, 'own follow-up', steam=OTHER)  # the author's reply: nothing new for the author
        self.assertEqual(self.unread(OTHER), [])
        self.assertEqual(self.unread(ADMIN), [mine])
        self.call({'action': 'seen', 'id': mine})
        self.aged(mine, OTHER)
        self.reply(mine, 'admin answer', steam=ADMIN)  # the admin's own reply is not unread for the admin
        self.assertEqual(self.unread(ADMIN), [])
        self.assertEqual(self.unread(OTHER), [mine])

    def test_a_reply_badges_an_admin_who_never_followed_the_note(self):
        legacy = self.put(1, author=OTHER)  # filed before admins were followed on creation
        third = '76561198000000003'
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', third, legacy, 'me too')
        self.assertEqual(self.unread(ADMIN), [legacy])
        self.assertEqual(self.unread(OTHER), [legacy])  # the note's author, whose follow row was missing too
        self.assertEqual(feedback.unread(self.db, TABLE_NAME, 'gamma', third), [])  # not the replier
        self.assertEqual(self.call({'action': 'seen', 'id': legacy})[0], 200)
        self.assertEqual(self.unread(ADMIN), [])
        self.aged(legacy, ADMIN)
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', third, legacy, 'and again')  # a second reply by someone else stays unread
        self.reply(legacy, 'a third', steam=OTHER)
        self.assertEqual(self.unread(ADMIN), [legacy])

    def test_a_reply_makes_a_read_note_unread_again_for_the_admin(self):
        nid = self.put(1, author=OTHER)
        feedback.follow(self.db, TABLE_NAME, 'gamma', ADMIN, nid, seen=1000)
        self.assertEqual(self.unread(ADMIN), [])
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', OTHER, nid, 'hello', now=2000)
        self.assertEqual(self.unread(ADMIN), [nid])
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', '76561198000000003', nid, 'second', now=2001)
        self.assertEqual(self.unread(ADMIN), [nid])
        self.assertEqual(self.call({'action': 'seen', 'id': nid})[0], 200)
        self.assertEqual(self.unread(ADMIN), [])

    def test_an_admins_reply_on_a_legacy_note_is_unread_for_the_author_only(self):
        nid = self.put(1, author=OTHER)
        self.reply(nid, 'answer', steam=ADMIN)
        self.assertEqual(self.unread(ADMIN), [])
        self.assertEqual(self.unread(OTHER), [nid])

    def test_an_admins_own_new_note_is_not_unread_for_the_admin(self):
        self.note({'comment': 'admin note', 'path': '/'}, steam=ADMIN)
        self.assertEqual(self.unread(ADMIN), [])

    def test_seen_does_nothing_for_a_non_follower(self):
        nid = self.put(1)
        self.assertEqual(self.call({'action': 'seen', 'id': nid}, steam=OTHER)[0], 200)
        self.assertNotIn('Item', self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', OTHER, nid)))
        self.assertFalse(self.call(query='scope=site', steam=OTHER)[1]['notes'][0]['following'])

    def test_resolve_and_backlog_make_the_authors_note_unread(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=OTHER)['id']
        self.assertEqual(self.unread(OTHER), [])
        self.aged(mine, OTHER)
        status, _ = self.call({'action': 'backlog', 'id': mine, 'on': True})
        self.assertEqual(status, 200)
        self.assertEqual(self.unread(OTHER), [mine])
        self.call({'action': 'seen', 'id': mine}, steam=OTHER)
        self.assertEqual(self.unread(OTHER), [])
        self.aged(mine, OTHER)
        self.call({'action': 'resolve', 'id': mine, 'resolved': True, 'outcome': 'done', 'close_note': 'fixed'})
        self.assertEqual(self.unread(OTHER), [mine])
        self.call({'action': 'seen', 'id': mine}, steam=OTHER)
        self.aged(mine, OTHER)
        self.call({'action': 'resolve', 'id': mine, 'resolved': False})
        self.assertEqual(self.unread(OTHER), [mine])
        # an edit by the author is not activity
        self.call({'action': 'seen', 'id': mine}, steam=OTHER)
        self.call({'action': 'edit', 'id': mine, 'comment': 'changed'}, steam=OTHER)
        self.assertEqual(self.unread(OTHER), [])

    def test_unread_notes_read_by_id_across_statuses_and_masked(self):
        old = self.note({'comment': 'old', 'path': '/'}, steam=OTHER)['id']
        back = self.note({'comment': 'back', 'path': '/'}, steam=OTHER)['id']
        quiet = self.note({'comment': 'quiet', 'path': '/'}, steam=OTHER)['id']
        theirs = self.note({'comment': 'theirs', 'path': '/'}, steam=ADMIN)['id']
        for nid in (old, back, quiet):
            self.aged(nid, OTHER)
        self.call({'action': 'resolve', 'id': old, 'resolved': True, 'outcome': 'done', 'close_note': 'fixed'})
        self.call({'action': 'backlog', 'id': back, 'on': True})
        self.reply(theirs, 'hi', steam=OTHER)  # the caller's own activity on someone else's note
        # a one-note page cannot hold them: the read goes by id, not by page
        with patch.object(feedback, 'PAGE_SIZE', 1):
            status, data = self.call(query='unread=1&notes=1', steam=OTHER)
        self.assertEqual(status, 200, data)
        self.assertEqual(sorted(n['id'] for n in data['notes']), sorted([old, back]))
        self.assertEqual(data['unread'], 2)
        self.assertTrue(all(n['unread'] and n['following'] for n in data['notes']))
        self.assertEqual({n['id']: n['resolved'] for n in data['notes']}, {old: True, back: False})
        self.assertNotIn(ADMIN, json.dumps(data['notes']))
        self.assertEqual(data['me'], OTHER)
        self.assertNotIn(quiet, [n['id'] for n in data['notes']])
        # the plain count read is unchanged
        self.assertNotIn('notes', self.call(query='unread=1', steam=OTHER)[1])

    def test_unread_notes_empty_when_none_and_other_players_notes_stay_out(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=OTHER)['id']
        self.aged(mine, OTHER)
        self.reply(mine, 'x', steam=ADMIN)
        status, data = self.call(query='unread=1&notes=1', steam=ADMIN)
        self.assertEqual((status, data['unread'], data['notes']), (200, 0, []))
        self.assertEqual(self.call(query='unread=1&notes=1', steam=OTHER)[1]['unread'], 1)

    def test_unread_notes_for_an_admin_reader_keep_ids_and_a_player_sees_masked_authors(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=ADMIN)['id']
        self.aged(mine, ADMIN)
        self.reply(mine, 'x', steam=OTHER)
        note = self.call(query='unread=1&notes=1', steam=ADMIN)[1]['notes'][0]
        self.assertEqual(note['author'], ADMIN)
        self.aged(mine, OTHER)
        self.reply(mine, 'y', steam=ADMIN)
        note = self.call(query='unread=1&notes=1', steam=OTHER)[1]['notes'][0]
        self.assertNotEqual(note['author'], ADMIN)

    def test_follow_on_create_and_plus(self):
        mine = self.note({'comment': 'mine', 'path': '/'}, steam=OTHER)['id']
        follow = self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', OTHER, mine))['Item']
        self.assertEqual(follow['seen'], follow['at'])
        self.call({'action': 'plus', 'id': mine, 'on': True})
        self.assertIn('Item', self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', ADMIN, mine)))
        self.call({'action': 'plus', 'id': mine, 'on': False})  # off leaves it
        self.assertTrue(self.call(query='scope=site')[1]['notes'][0]['following'])
        # a +1 keeps an existing seen
        feedback.follow(self.db, TABLE_NAME, 'gamma', ADMIN, mine, seen=5)
        self.call({'action': 'plus', 'id': mine, 'on': True})
        key = feedback.follow_key('gamma', ADMIN, mine)
        self.assertEqual(self.db.get_item(TableName=TABLE_NAME, Key=key)['Item']['seen']['N'], '5')
        self.assertEqual(self.call(query='scope=site')[1]['notes'][0]['reply_count'], 0)

    def test_mod_note_has_a_follow_row(self):
        body = {'steamId': OTHER, 'ticket': 't', 'comment': 'from the game', 'modVersion': 'v1'}
        event = self.event(body)
        event.update(rawPath='/mod/feedback', cookies=[])
        with patch.dict(os.environ, {'ENTRY': 'mod', 'FEEDBACK_ORIGIN': 'https://gamma.test'}), \
                patch.object(handler, 'verify_ticket', return_value=OTHER):
            self.assertEqual(handler.lambda_handler(event, None)['statusCode'], 200)
        nid = self.ids('scope=site')[0]
        self.assertIn('Item', self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', OTHER, nid)))

    def test_scope_mine_lists_followed_notes_by_activity(self):
        a, b, c = self.put(1), self.put(2), self.put(3, category='bug')
        for nid in (a, b, c):
            feedback.follow(self.db, TABLE_NAME, 'gamma', OTHER, nid, now=1)
        self.put(4)  # not followed
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', ADMIN, a, 'ping')  # a is now the freshest
        status, data = self.call(query='scope=mine', steam=OTHER)
        self.assertEqual((status, data['next']), (200, None))
        self.assertEqual([n['id'] for n in data['notes']], [a, c, b])
        self.assertTrue(data['notes'][0]['unread'])
        self.assertEqual(self.ids('scope=mine&category=bug', steam=OTHER), [c])
        self.assertEqual(self.ids('scope=mine&status=resolved', steam=OTHER), [])
        self.assertEqual(self.ids('scope=mine', steam=ADMIN), [a])  # the replier follows what they replied to
        self.assertEqual(self.call(query='scope=mine&env=prod', steam=OTHER)[1]['notes'], [])

    def test_backfill_follows_dry_run_then_apply(self):
        a, b = self.put(1), self.put(2, author=OTHER)
        self.db.put_item(TableName=TABLE_NAME, Item=feedback.vote_item('gamma', a, OTHER, 5))
        feedback.follow(self.db, TABLE_NAME, 'gamma', ADMIN, a, seen=1)  # already there
        dry = feedback.backfill_follows(self.db, TABLE_NAME, 'gamma')
        self.assertEqual(dry, {'notes': 2, 'wanted': 3, 'existing': 1, 'missing': 2, 'created': 0})
        self.assertEqual(self.unread(OTHER), [])
        self.assertNotIn('Item', self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', OTHER, b)))
        done = feedback.backfill_follows(self.db, TABLE_NAME, 'gamma', apply=True)
        self.assertEqual((done['missing'], done['created']), (2, 2))
        self.assertEqual(self.db.get_item(TableName=TABLE_NAME, Key=feedback.follow_key('gamma', ADMIN, a))
                         ['Item']['seen']['N'], '1')  # not overwritten
        self.assertEqual(feedback.backfill_follows(self.db, TABLE_NAME, 'gamma', apply=True)['missing'], 0)
        self.assertEqual(sorted(self.ids('scope=mine', steam=OTHER)), sorted([a, b]))

    def test_old_notes_list_unchanged_and_new_rows_stay_out_of_lists(self):
        nid = self.put(1)
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', OTHER, nid, 'hi')
        status, data = self.call(query='scope=site')
        self.assertEqual([n['id'] for n in data['notes']], [nid])
        self.assertEqual(self.ids('status=open'), [nid])
        self.assertEqual(len(feedback.all_notes(self.db, TABLE_NAME, 'gamma')), 1)
        old = self.put(2)
        note, = [n for n in self.call(query='scope=site')[1]['notes'] if n['id'] == old]
        self.assertEqual((note['id'], note['reply_count'], note['activity'], note['following'], note['unread']),
                         (old, 0, 0, False, False))
        self.assertNotIn('replies', data)

    # --- owner badge, needs info, reports ---------------------------------------------------

    def quoted(self, nid):
        return urllib.parse.quote(nid)

    def test_admin_authors_are_tagged_and_the_tag_survives_masking(self):
        mine = self.put(1, author=OTHER)
        theirs = self.put(2)  # written by ADMIN
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', ADMIN, mine, 'from the owner', now=100)
        feedback.add_reply(self.db, TABLE_NAME, 'gamma', OTHER, mine, 'from a player', now=200)
        for steam in (OTHER, ADMIN):
            notes = {n['id']: n for n in self.call(query='scope=site', steam=steam)[1]['notes']}
            self.assertTrue(notes[theirs]['author_admin'])
            self.assertNotIn('author_admin', notes[mine])
            found = self.call(query='id=' + self.quoted(mine), steam=steam)[1]
            self.assertNotIn('author_admin', found['notes'][0])
            self.assertEqual([r.get('author_admin', False) for r in found['replies']], [True, False])
        as_other = self.call(query='scope=site', steam=OTHER)[1]['notes']
        self.assertNotIn(ADMIN, json.dumps(as_other))  # masked, yet still tagged
        status, data = self.reply(mine, 'again', steam=ADMIN)
        self.assertTrue(data['reply']['author_admin'])
        status, data = self.reply(mine, 'plain', steam=OTHER)
        self.assertNotIn('author_admin', data['reply'])
        self.assertNotIn('author_admin', json.loads(self.stored(mine)['body']['S']))
        made = self.note({'comment': 'owner note', 'path': '/'})
        self.assertTrue(made['author_admin'])
        self.assertNotIn('author_admin', json.loads(self.stored(made['id'])['body']['S']))

    def waiting_note(self, i=1, **fields):
        nid = self.put(i, author=OTHER, **fields)
        feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, nid, 'Which page was it?', now=500)
        return nid

    def body(self, nid):
        return json.loads(self.stored(nid)['body']['S'])

    def test_ask_posts_a_reply_marks_waiting_and_lights_the_authors_unread(self):
        nid = self.put(1, author=OTHER)
        feedback.follow(self.db, TABLE_NAME, 'gamma', OTHER, nid, seen=1)
        posted = feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, nid, ' Which page? ', now=500)
        self.assertEqual((posted['comment'], posted['author']), ('Which page?', ADMIN))
        self.assertEqual(self.body(nid)['waiting'], {'by': ADMIN, 'at': 500})
        self.assertEqual(self.stored(nid)['st']['S'], 'open#' + nid)  # still open
        self.assertEqual(self.unread(OTHER), [nid])
        self.assertEqual(self.ids('status=open'), [nid])
        self.assertEqual(self.ids('status=waiting'), [nid])
        self.assertEqual(self.call(query='scope=site', steam=OTHER)[1]['notes'][0]['waiting'],
                         {'by': 'p' + hmac.new(b'test-secret', ADMIN.encode(), hashlib.sha256).hexdigest()[:12],
                          'at': 500})
        self.assertEqual(len(feedback.replies(self.db, TABLE_NAME, 'gamma', nid)), 1)
        self.assertEqual(self.stored(nid)['reply_count']['N'], '1')

    def test_ask_off_needs_no_comment_and_a_resolved_note_cannot_be_asked(self):
        nid = self.waiting_note()
        self.assertIsNone(feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, nid, None, on=False))
        self.assertNotIn('waiting', self.body(nid))
        self.assertEqual(len(feedback.replies(self.db, TABLE_NAME, 'gamma', nid)), 1)  # no extra reply
        feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, nid, None, on=False)  # already off: nothing happens
        done = self.put(2, resolved=True)
        with self.assertRaises(feedback.Refused):
            feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, done, 'Hello?')
        self.assertEqual(feedback.replies(self.db, TABLE_NAME, 'gamma', done), [])
        with self.assertRaises(feedback.Refused):
            feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, note_id(99), 'Hello?')

    def test_the_authors_reply_resolve_and_backlog_clear_waiting(self):
        nid = self.waiting_note(1)
        self.reply(nid, 'someone else', steam=ADMIN)  # the owner's own follow-up does not clear it
        self.assertIn('waiting', self.body(nid))
        self.assertEqual(self.reply(nid, 'On the runs page')[0], 200)  # the author
        self.assertNotIn('waiting', self.body(nid))
        self.assertEqual(self.ids('status=waiting'), [])
        stranger = self.waiting_note(2)
        self.call({'action': 'plus', 'id': stranger, 'on': True}, steam=ADMIN)
        self.assertIn('waiting', self.body(stranger))  # a +1 is not an answer
        done = self.waiting_note(3)
        self.call({'action': 'resolve', 'id': done, 'resolved': True, 'outcome': 'declined', 'close_note': 'x'})
        self.assertNotIn('waiting', self.body(done))
        later = self.waiting_note(4)
        self.call({'action': 'backlog', 'id': later, 'on': True})
        self.assertNotIn('waiting', self.body(later))
        self.assertEqual(self.ids('status=waiting'), [stranger])
        self.assertEqual(self.ids('status=open'), [stranger, nid])

    def test_waiting_filter_on_site_page_and_mine(self):
        a = self.waiting_note(1, category='bug')
        b = self.waiting_note(2, category='feature', path='/b')
        c = self.put(3, author=OTHER, category='bug')  # open, not waiting
        d = self.waiting_note(4)
        feedback.ask(self.db, TABLE_NAME, 'gamma', ADMIN, d, None, on=False)
        self.assertEqual(sorted(self.ids('scope=site&status=waiting')), sorted([a, b]))
        self.assertEqual(self.ids('scope=site&status=waiting&category=bug'), [a])
        self.assertEqual(self.ids('scope=page&path=%2Fb&status=waiting'), [b])
        self.assertEqual(self.ids('scope=page&path=%2Fa&status=waiting'), [a])
        self.assertEqual(self.ids('scope=page&path=%2Fa&status=waiting&category=feature'), [])
        self.assertEqual(sorted(self.ids('scope=mine&status=waiting', steam=OTHER)), sorted([a, b]))
        self.assertEqual(sorted(self.ids('scope=mine&status=open', steam=OTHER)), sorted([a, b, d]))
        with patch.object(feedback, 'PAGE_SIZE', 1):
            self.assertEqual(self.every('scope=site&status=waiting'), [b, a])
        self.assertNotIn(c, self.ids('scope=site&status=waiting'))

    def reported(self, steam=OTHER, author=ADMIN, nid=None):
        nid = nid or self.put(1)
        rid = feedback.add_reply(self.db, TABLE_NAME, 'gamma', author, nid, 'rude', now=100)['id']
        return nid, rid

    def pending(self, nid):
        return int(self.stored(nid).get('reports_pending', {}).get('N', '0'))

    def test_report_once_per_player_and_counts_pending_per_reply(self):
        nid, first = self.reported()
        second = feedback.add_reply(self.db, TABLE_NAME, 'gamma', ADMIN, nid, 'also rude', now=200)['id']
        third = '76561198000000003'
        status, data = self.call({'action': 'report', 'reply': first}, steam=OTHER)
        self.assertEqual(status, 200, data)
        self.assertTrue(data['reply']['reported'])
        self.assertNotIn('report_count', data['reply'])  # admin-only
        self.assertNotIn('reports_open', data['reply'])
        self.assertEqual(self.pending(nid), 1)
        self.assertEqual(self.call({'action': 'report', 'reply': first}, steam=OTHER)[0], 200)  # a repeat
        stored = json.loads(self.db.get_item(TableName=TABLE_NAME, Key={'env': {'S': 'gamma'}, 'sk': {'S': first}})
                            ['Item']['body']['S'])
        self.assertEqual((stored['report_count'], stored['reports_open']), (1, True))
        self.assertEqual(self.pending(nid), 1)
        row = {'env': {'S': 'gamma'}, 'sk': {'S': f'report#{first}#{OTHER}'}}
        self.assertIn('at', self.db.get_item(TableName=TABLE_NAME, Key=row)['Item'])
        feedback.report_reply(self.db, TABLE_NAME, 'gamma', third, first)  # another player, same reply
        self.assertEqual(self.pending(nid), 1)  # the reply was already open
        self.assertEqual(self.call({'action': 'report', 'reply': second}, steam=OTHER)[0], 200)
        self.assertEqual(self.pending(nid), 2)
        _, admin_view = self.call(query='id=' + self.quoted(nid))
        counts = {r['id']: (r.get('report_count'), r.get('reports_open')) for r in admin_view['replies']}
        self.assertEqual(counts, {first: (2, True), second: (1, True)})
        self.assertEqual(admin_view['notes'][0]['reports_pending'], 2)
        self.assertNotIn('reported', admin_view['replies'][0])  # the owner reported nothing
        self.assertEqual(self.call(query='scope=site')[1]['notes'][0]['reports_pending'], 2)

    def test_report_refusals_and_throttle(self):
        nid, rid = self.reported(author=OTHER)
        self.assertEqual(self.call({'action': 'report', 'reply': rid}, steam=OTHER)[0], 403)  # own reply
        self.assertEqual(self.pending(nid), 0)
        self.assertEqual(self.call({'action': 'report', 'reply': 'reply#nope'})[0], 400)
        self.assertEqual(self.call({'action': 'report', 'reply': rid[:-8] + '00000000'})[0], 404)
        self.assertEqual(self.call({'action': 'report', 'reply': rid, 'env': 'prod'})[0], 403)
        with patch.object(feedback, 'RATE_WRITES', 2):
            self.assertEqual(self.call({'action': 'report', 'reply': rid}, steam=ADMIN)[0], 200)
            self.assertEqual(self.call({'action': 'report', 'reply': rid}, steam=ADMIN)[0], 429)

    def test_reported_flag_is_per_caller_and_admin_fields_stay_hidden(self):
        nid, rid = self.reported()
        self.call({'action': 'report', 'reply': rid}, steam=OTHER)
        bystander = '76561198000000003'
        with patch.dict(os.environ, {'ALLOWED_STEAM_IDS': f'{ADMIN},{OTHER},{bystander}'}):
            for steam, flagged in ((OTHER, True), (bystander, False)):
                data = self.call(query='id=' + self.quoted(nid), steam=steam)[1]
                reply, = data['replies']
                self.assertEqual(reply.get('reported', False), flagged)
                self.assertNotIn('report_count', reply)
                self.assertNotIn('reports_open', reply)
                self.assertNotIn('reports_pending', data['notes'][0])
                self.assertNotIn('reports_pending', self.call(query='scope=site', steam=steam)[1]['notes'][0])
        self.assertEqual(feedback.reported_by(self.db, TABLE_NAME, 'gamma', OTHER, [rid]), {rid})
        self.assertEqual(feedback.reported_by(self.db, TABLE_NAME, 'gamma', OTHER, []), set())

    def test_hide_and_clear_reports_lower_the_pending_count_once(self):
        nid, first = self.reported()
        second = feedback.add_reply(self.db, TABLE_NAME, 'gamma', ADMIN, nid, 'again', now=200)['id']
        for rid in (first, second):
            self.call({'action': 'report', 'reply': rid}, steam=OTHER)
        self.assertEqual(self.pending(nid), 2)
        status, data = self.call({'action': 'hide', 'reply': first, 'hidden': True})
        self.assertEqual((status, data['reply']['reports_open']), (200, False))
        self.assertEqual(self.pending(nid), 1)
        self.call({'action': 'hide', 'reply': first, 'hidden': True})  # again: nothing to lower
        self.call({'action': 'hide', 'reply': first, 'hidden': False})
        self.assertEqual(self.pending(nid), 1)
        row = feedback.clear_reports(self.db, TABLE_NAME, 'gamma', ADMIN, second)
        self.assertFalse(row['reports_open'])
        self.assertEqual(row['report_count'], 1)
        self.assertEqual(self.pending(nid), 0)
        feedback.clear_reports(self.db, TABLE_NAME, 'gamma', ADMIN, second)
        self.assertEqual(self.pending(nid), 0)
        # reporting again is still a no-op, so a cleared reply stays cleared
        self.call({'action': 'report', 'reply': second}, steam=OTHER)
        self.assertEqual(self.pending(nid), 0)
        # a different player reopens it
        feedback.report_reply(self.db, TABLE_NAME, 'gamma', '76561198000000003', second)
        self.assertEqual(self.pending(nid), 1)

    def test_digest_counts_waiting_and_reported_and_sends_daily_on_reports(self):
        now, day = 1_800_000_000, 86400
        def note(created, **extra):
            return {'created': created, 'author': ADMIN, 'comment': 'c', 'path': '/p', 'resolved': False, **extra}
        old = [note(now - 5 * day, waiting={'by': ADMIN, 'at': now - day}), note(now - 6 * day),
               note(now - 7 * day, backlog={'at': now}, waiting={'by': ADMIN, 'at': 1})]
        data = feedback.report_data(old, now, 'weekly', 'https://g.test', 'Gamma')
        self.assertEqual((data['waiting'], data['reported']), (1, 0))
        self.assertIsNone(feedback.report_data(old, now, 'daily', 'https://g.test', 'Gamma'))
        flagged = old + [note(now - 9 * day, reports_pending=2), note(now - 9 * day, reports_pending=0)]
        data = feedback.report_data(flagged, now, 'daily', 'https://g.test', 'Gamma')
        self.assertEqual((data['new'], data['waiting'], data['reported'], data['rows']), (0, 1, 1, []))
        _, body = feedback.build_report(flagged, now, 'daily', 'https://g.test', 'Gamma')
        self.assertIn('Needs info: 1', body)
        self.assertIn('Replies reported: 1 (feedback_batch.py reports)', body)
        _, weekly = feedback.build_report(flagged, now, 'weekly', 'https://g.test', 'Gamma')
        self.assertIn('backlog: 1, Needs info: 1', weekly)
        self.assertIn('Replies reported: 1 (feedback_batch.py reports)', weekly)
        _, quiet = feedback.build_report(old, now, 'weekly', 'https://g.test', 'Gamma')
        self.assertNotIn('Replies reported', quiet)


if __name__ == '__main__':
    unittest.main()
